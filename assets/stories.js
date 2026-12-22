'use strict';

// One ordered list per story. The sidebar and full-file reader are shared
// with ordinary worktrees; story navigation never copies or moves a checkout.
function storyView({request,rows,open,active,visit,showList,home}){
  const list=$('storyList'),closed=new Set(),searchClosed=new Set(),items=new Map();
  const form=$('sliceForm'),dialog=$('sliceDialog'),tree=$('sliceTree'),choose=$('storySelect');
  const sourcesById=new Map();
  const editor=$('storyEditor'),review=$('reviewSlice'),jump=$('storyJump');
  let groups=[],stamp=null,query='',generation=0,failed='',pin=false,commitLoad=0,editing=null;
  const readKey=()=>active()?.slice?active().id:null;
  const sourceText=row=>row.tip?(row.initial?'Empty tree':row.baseline.slice(0,8))+' → '+row.tip.slice(0,8):
    (row.branch||'Detached HEAD')+' · from '+row.baseline.slice(0,8);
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
  let reading=false;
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
    if(!data)return;
    const key=[data.state,data.count,data.blocked,data.reason,data.added,data.removed].join('|');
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
    if(active()||document.hidden||$('stories').hidden||dialog.open||editor.open)return;
    for(const row of visible){
      if(!force&&row.checked&&(row.tip&&row.summary?.state!=='unavailable'||Date.now()-row.checked<2200))continue;
      if(force||!counting.has(row)&&!pending.has(row))pending.set(row,force);
    }
    if(!reading)drain();
  }
  const onList=()=>!active()&&!document.hidden&&!$('stories').hidden;
  function accept(row,data){
    if(!data||!onList()||items.get(row.id)!==row)return;
    row.summary=data;
    row.checked=Date.now();
    paintSummary(row);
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
      try{ready=await request('stories/counts','POST','',force,pins.map(row=>row.id))||{}}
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
        try{accept(row,await request('stories/'+row.id,'GET','',force))}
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
  }
  function commitButton(item,side,caption){
    const button=el('button','storyCommit '+(side?'endCommit':'startCommit'),caption);
    button.type='button';
    button.title=(side?'Change ending commit':'Change starting commit')+' · '+caption;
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
  function sliceRow(item,index){
    const line=el('div','sliceLine'),body=el('div','sliceBody'),button=el('button','sliceOpen');
    const badge=el('span','sliceNumber',String(index+1).padStart(2,'0'));
    const main=el('span','sliceMain'),meta=el('span','sliceMeta');
    const title=el('span','sliceTitle',item.title),descr=sourceText(item);
    const flag=el('span','sourceFlag',item.tip?'Commit':'Live');
    line.dataset.key=item.id;
    line.classList.toggle('reviewed',item.reviewed);
    flag.dataset.type=item.tip?'commit':'live';
    const source=el('span','sliceSource');
    if(!item.tip)source.append(el('span','sliceBranch',(item.branch||'Detached HEAD')+' · from'));
    source.append(commitButton(item,0,item.initial?'Empty tree':item.baseline.slice(0,8)));
    if(item.tip)source.append(' → ',commitButton(item,1,item.tip.slice(0,8)));
    meta.append(el('strong','',item.project),icon(item.tip?'commit':'branch'),source);
    button.append(title);
    main.append(button,meta);
    item.line=line;
    item.stats=el('span','sliceStats');
    item.stats.id='sliceStats-'+item.id;
    button.setAttribute('aria-describedby',item.stats.id);
    paintSummary(item);
    body.append(badge,main,item.stats,flag,icon('right'));
    button.setAttribute('aria-label','Open slice '+(index+1)+', '+item.title+', '+item.project+', '+descr+(item.reviewed?', reviewed':''));
    button.title=item.title+'\n'+item.project+' · '+descr;
    button.onclick=()=>open(item);
    item.node=button;
    const done=el('span','sliceDone');
    body.insertBefore(done,flag);
    if(item.reviewed){
      done.title='Reviewed';done.append(icon('check'));
      badge.append(icon('check'));
    }
    const edit=action('edit','Edit slice '+item.title,()=>editItem(item));
    edit.setAttribute('aria-haspopup','dialog');
    edit.classList.add('editSlice');
    line.append(body,edit);
    observer.observe(line);
    return line;
  }
  function draw(){
    observer.disconnect();visible.clear();pending.clear();
    const focus=document.activeElement;
    const key=focus?.closest('[data-key]')?.dataset.key;
    const focusClass=focus?.className;
    const fragment=document.createDocumentFragment();
    for(const story of groups){
      const card=el('article','storyCard'),heading=el('div','storyHeading');
      const toggle=action('down',story.title,()=>{
        const folds=query?searchClosed:closed;
        if(folds.has(story.id))folds.delete(story.id);else folds.add(story.id);
        filter(query);
      },story.title,'storyTitle');
      const n=story.slices.length,done=completed(story);
      const progress=el('span','storyProgress',done+' / '+n+' reviewed');
      progress.style.setProperty('--complete',n?100*done/n+'%':'0%');
      if(n&&done===n)progress.classList.add('complete');
      const addButton=action('plus','Add slice to '+story.title,()=>add(null,story.id),'Add slice','appendSlice');
      const editButton=action('edit','Edit story '+story.title,()=>editItem(story),'Edit','tool editStory');
      for(const button of [addButton,editButton])button.setAttribute('aria-haspopup','dialog');
      heading.append(toggle,progress,addButton,editButton);
      card.dataset.key=story.id;
      const body=el('div','storyRows');
      body.id='slices-'+story.id;
      toggle.setAttribute('aria-controls',body.id);
      story.slices.forEach((row,i)=>body.append(sliceRow(row,i)));
      if(!n)body.append(el('p','emptyStory','Add a slice to start this review.'));
      card.append(heading,body);
      story.node=card;
      story.toggle=toggle;
      story.body=body;
      fragment.append(card);
    }
    list.replaceChildren(fragment);
    filter(query);
    if(key&&typeof focusClass==='string'){
      const parent=[...list.querySelectorAll('[data-key]')].find(n=>n.dataset.key===key);
      [...parent?.querySelectorAll('button')||[]].find(b=>b.className===focusClass)?.focus({preventScroll:true});
    }
    if(readKey())bar(active());
  }
  function apply(data){
    const recovered=!!failed;
    failed='';
    const version=JSON.stringify(data);
    if(version===stamp){if(recovered)filter(query);return}
    stamp=version;
    const previous=new Map(items);
    items.clear();
    groups=data;
    for(const group of groups){
      group.slices=group.slices.map(meta=>{
        const search=[group.title,meta.title,meta.project,meta.branch,meta.tip,meta.baseline].join(' ').toLowerCase();
        // A new range needs fresh counts and a new diff, even under the same slice ID.
        const prior=previous.get(meta.id);
        const same=prior&&prior.baseline===meta.baseline&&prior.tip===meta.tip;
        const row=Object.assign(same?prior:{},meta,{slice:true,owner:group,search,
          label:meta.tip?meta.tip.slice(0,10):meta.branch||'Detached HEAD',location:meta.project});
        items.set(meta.id,row);
        return row;
      });
    }
    const key=readKey();
    if(key&&!items.has(key))home('This slice was removed.');
    else if(key&&items.get(key)!==active())open(items.get(key),false);
    draw();
  }
  async function refresh(force=false){
    const requestID=++generation;
    try{
      const data=await request('stories','GET','',force);
      if(requestID!==generation)return;
      apply(data.stories||data);
      for(const [id,summary] of Object.entries(data.counts||{})){
        const row=items.get(id);
        if(row)accept(row,summary);
      }
      check(force);
    }catch(error){
      if(requestID!==generation)return;
      failed=error.message;
      filter(query);
    }
  }
  async function change(data,closeOnSave=null){
    ++generation;
    const response=await request('stories','POST','',false,data);
    ++generation;
    closeOnSave?.close();
    apply(response.stories);
    return response.result;
  }
  function filter(value){
    if(query!==value)searchClosed.clear();
    query=value;
    if($('stories').hidden)return;
    let shown=0;
    const words=value.toLowerCase().trim().split(/\s+/);
    for(const story of groups){
      const name=story.title.toLowerCase();
      const all=words.every(w=>name.includes(w));
      let matches=0;
      for(const item of story.slices){
        const visible=all||words.every(w=>item.search.includes(w));
        item.line.hidden=!visible;
        if(visible)matches++;
      }
      story.node.hidden=!all&&!matches;
      if(!story.node.hidden)shown++;
      const folded=(value?searchClosed:closed).has(story.id);
      story.body.hidden=folded;
      story.toggle.setAttribute('aria-expanded',String(!folded));
      setIcon(story.toggle.firstChild,folded?'right':'down');
    }
    text($('total'),value?shown+' / '+groups.length:String(groups.length));
    $('storyEmpty').hidden=!!shown&&!failed;
    $('storyStart').hidden=!!failed||!rows.size&&!groups.length;
    $('newStory').disabled=!rows.size||!!failed;
    const empty=!groups.length;
    text($('storyPrompt'),failed?'Stories unavailable':!empty?'No matching stories':'Review related changes together');
    text($('storyHelp'),failed||(!empty?'Try a different name, repository or branch.':!rows.size?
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
    if(!row)return;
    text($('sliceLocation'),row.location);
    $('sliceLocation').title=row.location;
    $('useLive').setAttribute('aria-pressed',String(!pin));
    $('useCommit').setAttribute('aria-pressed',String(pin));
    $('commitField').hidden=!pin;
    $('storyNameField').hidden=!!choose.value;
    $('storyName').required=!choose.value;
    customField($('commitSelect'),$('sliceCommit'),pin);
    customField($('baseSelect'),$('sliceBase'),$('baseChoice').open);
    text($('sliceHint'),pin?'Keep this commit’s diff even if the worktree moves on.':
      'Track saved edits and future commits from '+(row.oid.slice(0,8)||'HEAD')+'.');
    $('sliceLabel').placeholder=pin?'Use the commit title':row.label;
    text($('saveSlice'),choose.value?'Add slice':'Create story');
  }
  async function commits(reset=false){
    const id=tree.value,visit=++commitLoad,row=sourcesById.get(id);
    const end=$('commitSelect'),base=$('baseSelect');
    const automatic=pin?'First parent of the commit':'Current HEAD · '+row.oid.slice(0,8);
    function populate(history,reset){
      // An older commit or an unmerged branch may be absent from HEAD's
      // recent history. Keep its title and exact ID in the picker.
      const chosen=row.preferred;
      const choices=chosen&&!history.some(c=>c.oid===chosen.oid)?[chosen,...history]:history;
      revisions(end,choices,reset?chosen?.oid||row.oid||'HEAD':end.value);
      revisions(base,history,reset?'':base.value,automatic);
      source();
    }
    if(reset)$('sliceBase').value=$('sliceCommit').value='';
    populate(row.history||[row],reset);
    if(row.history||!pin&&!$('baseChoice').open)return;
    try{
      const history=await request('stories/commits/'+id);
      if(visit!==commitLoad||tree.value!==id||!dialog.open||!history?.length)return;
      row.history=history;
      populate(history,false);
    }catch{/* A typed local revision is still available. */}
  }
  async function add(row=null,owner=null,newStory=false,preferred=null){
    if(!rows.size){notify('Open a local repository first');return}
    const origin=visit(),selection=++commitLoad;
    await refresh();
    // Opening another result or leaving the list cancels a pending picker.
    if(visit()!==origin||selection!==commitLoad||dialog.open||active())return;
    if(failed){notify(failed);return}
    if(row&&!rows.has(row.id)){notify('Worktree no longer available. Refresh the repository.');return}
    form.reset();
    pin=!!preferred;
    $('baseChoice').open=false;
    $('sliceError').textContent='';
    const allowed=groups.length&&!newStory;
    $('storyChoice').hidden=!allowed;
    choose.replaceChildren(...groups.map(g=>option(g.id,g.title)),option('','Create a new story…'));
    choose.value=owner||(allowed?groups[0].id:'');
    const sources=[...rows.values()].sort((a,b)=>Number(b.summary.state==='changed')-Number(a.summary.state==='changed')||
      a.project.localeCompare(b.project)||a.label.localeCompare(b.label));
    sourcesById.clear();
    for(const {id,project,label,binding,location,oid,subject} of sources)
      sourcesById.set(id,{project,label,binding,location,oid,subject});
    const caption=r=>[r.project,r.label,r.oid.slice(0,8)].filter(Boolean).join(' · ');
    const counts=new Map();
    for(const r of sources)counts.set(caption(r),(counts.get(caption(r))||0)+1);
    tree.replaceChildren(...sources.map(r=>{
      const text=caption(r);
      const entry=option(r.id,counts.get(text)>1?text+' · '+r.location:text);
      entry.title=r.location;
      return entry;
    }));
    const last=groups.find(g=>g.id===owner)?.slices.at(-1);
    const sameProject=last?sources.filter(r=>r.group===last.group):[];
    const selected=row||sameProject.find(r=>r.binding===last.branch)||sameProject[0];
    if(selected&&sourcesById.has(selected.id)){
      tree.value=selected.id;
      sourcesById.get(selected.id).preferred=preferred;
    }
    text($('sliceDialogTitle'),allowed?'Add to story':'New story');
    commits(true);
    dialog.showModal();
    (choose.value?row?choose:tree:$('storyName')).focus();
  }
  $('newStory').onclick=()=>add(null,null,true);
  choose.onchange=source;
  tree.onchange=()=>commits(true);
  $('useLive').onclick=()=>{if(pin){pin=false;commits()}};
  $('useCommit').onclick=()=>{if(!pin){pin=true;commits()}};
  $('baseChoice').ontoggle=()=>{if(dialog.open)commits()};
  $('baseSelect').onchange=$('commitSelect').onchange=source;
  form.onsubmit=async e=>{
    e.preventDefault();
    const row=sourcesById.get(tree.value);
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
    const automatic=item.tip?'First parent of ending commit':'';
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
  $('removeStoryItem').onclick=async()=>{
    const warning=$('removeWarning'),item=editing;
    if(warning.hidden){
      warning.hidden=false;
      text(warning,item.slice?'Remove this slice from the story? Git files and commits stay in place.':
        'Delete this story and all its tracking entries? Git files and commits stay in place.');
      text($('removeStoryItem'),'Confirm removal');
      return;
    }
    try{
      await change({action:item.slice?'remove':'delete-story',id:item.id});
      editor.close();
      notify(item.slice?'Slice removed':'Story deleted');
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
    jump.replaceChildren(...groups.filter(g=>g.slices.length).map(g=>{
      const section=el('optgroup');
      section.label=g.title;
      section.append(...g.slices.map((s,n)=>option(s.id,(n+1)+'. '+s.title)));
      return section;
    }));
    jump.value=row.id;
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
      row.reviewed=!!summary.reviewed;
      stamp=null;
      draw();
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
  return {add,filter,refresh,bar,sync,revision,get:id=>items.get(id),
    results:()=>list.querySelectorAll('.storyCard:not([hidden]) .storyRows:not([hidden]) .sliceLine:not([hidden]) .sliceOpen')};
}
