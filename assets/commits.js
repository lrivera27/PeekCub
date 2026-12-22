'use strict';

// The list and graph open the same immutable comparisons. A list visit
// fetches only history and the totals for rows that actually become visible.
function commitHistory({request,open,pin,canRead}){
  const panel=$('commits'),list=$('commitList'),branch=$('commitBranch'),more=$('moreCommits');
  const status=$('commitStatus'),total=$('commitCount'),clear=$('clearCommitSearch');
  const date=new Intl.DateTimeFormat(undefined,{month:'short',day:'numeric'});
  const olderDate=new Intl.DateTimeFormat(undefined,{month:'short',day:'numeric',year:'numeric'});
  const year=new Date().getFullYear();
  const visible=new Set(),saved=new Map(),filters=new Map();
  // Retain at most three screens of history in this window. Searching and
  // switching branches can then return to the exact rows and totals.
  let recent=[];
  const maxSavedRows=180;
  let page=null,timer=0,counting=false;
  const observer=new IntersectionObserver(entries=>{
    for(const entry of entries){
      const row=page?.items.get(entry.target.dataset.oid);
      if(!row||row.node!==entry.target)continue;
      if(entry.isIntersecting)visible.add(row);
      else visible.delete(row);
    }
    countVisible();
  });
  document.addEventListener('visibilitychange',countVisible);
  function paint(row,counts){
    const box=row.tally;
    box.replaceChildren();
    row.counted=true;
    if(!counts){
      box.title='Totals unavailable. Open the commit to inspect it.';
      box.append(el('span','','—'));
      return;
    }
    const n=counts.count;
    box.append(el('span','commitFiles',n===1?'1 file':n+' files'));
    if(n){
      const delta=el('span','numstat');
      stats(delta,counts.added,counts.removed);
      box.append(delta);
    }
  }
  async function countVisible(){
    if(counting)return;
    counting=true;
    try{
      while(!panel.hidden&&canRead()){
        const batch=[...visible].filter(r=>!r.counted).slice(0,24);
        if(!batch.length)break;
        const current=page;
        let result;
        try{
          result=await request('graph/counts','POST','',false,{tree:current.tree.id,tips:batch.map(r=>r.tip)});
        }catch{/* Keep the comparison accessible even if the summary exceeds its limit. */}
        if(current!==page)continue;
        for(const row of batch)paint(row,result?.[row.tip]);
      }
    }finally{counting=false}
  }
  function comparison(tree,tip,subject,node){
    return {commit:true,id:tree.id,tip,group:tree.group,project:tree.project,location:tree.location,
      label:tip.slice(0,8)+' · '+(subject||'(no subject)'),node};
  }
  function item(commit){
    const {tree}=page;
    const node=el('button','commitRow'),main=el('span','commitText'),summary=el('span','commitTally');
    const hash=commit.oid.slice(0,8),subject=commit.subject||'(no subject)';
    const row=comparison(tree,commit.oid,subject,node);
    row.tally=summary;
    node.dataset.oid=commit.oid;
    node.type='button';
    const day=new Date(commit.date*1000),valid=Number.isFinite(+day);
    const tags=commit.refs.join(' · ');
    const info=[commit.author,tags,commit.match].filter(Boolean);
    main.append(el('strong','commitTitle',subject));
    if(info.length)main.append(el('span','commitInfo',info.join(' · ')));
    const meta=el('span','commitMeta');
    const format=day.getFullYear()===year?date:olderDate;
    meta.append(el('code','commitHash',hash),el('span','commitDate',valid?format.format(day):''));
    node.title=[subject,...info,valid?day.toLocaleString():'',commit.oid].filter(Boolean).join('\n');
    node.append(icon('commit'),main,meta,summary,icon('right'));
    node.onclick=()=>open(row);
    const add=el('button','tool pinCommit');
    add.title='Add to story · '+hash;
    add.setAttribute('aria-label','Add commit '+hash+' to story');
    add.setAttribute('aria-haspopup','dialog');
    add.append(icon('addStory'));
    add.onclick=()=>pin(tree,commit);
    const entry=el('div','commitEntry');
    entry.append(node,add);
    row.entry=entry;
    return row;
  }
  function populateBranches(data){
    branch.replaceChildren(new Option('All branches',''));
    for(const b of data.branches)branch.add(new Option(b.name,b.ref,false,b.ref===page.ref));
    branch.disabled=!data.branches.length;
  }
  function footer(){
    const moreAvailable=page.next!==null;
    text(total,String(page.items.size)+(moreAvailable?'+':''));
    const empty=page.query?(moreAvailable?'No matches yet.':'No matching commits.'):'No commits yet.';
    text(status,page.items.size?'':empty);
    text(more,page.query?'Search older commits':'Load older commits');
    more.hidden=!moreAvailable;
    clear.hidden=!page.query||!!page.items.size;
  }
  async function read(older=false){
    const current=page;
    if(!current||current.busy)return;
    const paging=older&&document.activeElement===more;
    current.busy=true;
    current.error=false;
    more.hidden=true;
    text(status,older?'Loading older commits…':current.query?'Searching history…':'Loading commits…');
    try{
      const data=await request('graph','POST','',false,{tree:current.tree.id,branch:current.ref||null,
        offset:current.next,stamp:current.stamp,query:current.query,overview:true});
      if(current!==page)return;
      if(!data)throw Error('History unavailable. Refresh the repository.');
      if(!older){
        current.branches=data.branches;
        populateBranches(current);
        recent=recent.filter(p=>p.repo!==current.repo||p.stamp===data.stamp);
      }
      current.stamp=data.stamp;
      current.next=data.next;
      const batch=document.createDocumentFragment();
      let first=null;
      for(const commit of data.commits){
        if(current.items.has(commit.oid))continue;
        const row=item(commit);
        first??=row.node;
        current.items.set(row.tip,row);
        batch.append(row.entry);
        observer.observe(row.node);
      }
      list.append(batch);
      footer();
      if(paging&&!panel.hidden&&canRead())(first||(!more.hidden?more:branch)).focus();
    }catch(error){
      if(current!==page)return;
      recent=recent.filter(p=>p.repo!==current.repo);
      if(current.ref)branch.disabled=false;
      current.error=true;
      text(status,error.message);
      text(more,'Refresh history');
      more.hidden=false;
    }finally{current.busy=false}
  }
  function load(older=false){
    clearTimeout(timer);
    timer=0;
    page.loading=read(older);
  }
  async function ready(){
    // Enter immediately after typing should open the new result, even if
    // the search delay has not elapsed yet.
    const current=page;
    if(timer)load();
    if(!current.items.size)await current.loading;
    return current===page&&!panel.hidden&&!current.error;
  }
  function previous(repo,signature,ref,query,force){
    if(page?.stamp&&!page.busy&&!page.error)recent.unshift(page);
    recent=recent.filter(p=>p.repo!==repo||!force&&p.signature===signature);
    const index=recent.findIndex(p=>p.repo===repo&&p.ref===ref&&p.query===query);
    const hit=index<0?null:recent.splice(index,1)[0];
    let remaining=maxSavedRows;
    recent=recent.filter(p=>{
      if(p.items.size>remaining)return false;
      remaining-=p.items.size;
      return true;
    }).slice(0,3);
    return hit;
  }
  function show(repo,query='',force=false){
    panel.hidden=!repo;
    if(!repo){
      clearTimeout(timer);
      timer=0;
      return;
    }
    const tree=repo.members.find(row=>row.primary)||repo.members[0];
    const ref=filters.get(repo.id)||'';
    const signature=repo.signature;
    const same=page?.repo===repo;
    if(!force&&same&&page.signature===signature&&page.query===query&&page.ref===ref){
      if(!timer&&!page.loading)load();
      countVisible();
      return;
    }
    // Keep the first visible row and the default keyboard target in sync.
    if(query&&panel.nextElementSibling!==$('liveHeading'))$('liveHeading').before(panel);
    if(!query&&panel.nextElementSibling)$('watchLegend').after(panel);
    text($('commitCaption'),query?'Matching commits':'Recent commits');
    const typing=same&&page.query!==query&&query&&!force;
    clearTimeout(timer);
    timer=0;
    observer.disconnect();visible.clear();
    list.replaceChildren();more.hidden=clear.hidden=true;
    text(total,'');
    page=previous(repo,signature,ref,query,force);
    if(page){
      populateBranches(page);
      const batch=document.createDocumentFragment();
      for(const row of page.items.values()){
        batch.append(row.entry);
        if(!row.counted)observer.observe(row.node);
      }
      list.append(batch);
      footer();
      return;
    }
    if(!same){
      branch.replaceChildren(new Option('All branches',''));
      if(ref)branch.add(new Option(ref.replace(/^refs\/(heads|remotes)\//,''),ref,false,true));
      branch.disabled=true;
    }else branch.value=ref;
    page={repo,tree,query,ref,signature,items:new Map(),next:0,stamp:null};
    if(typing){
      text(status,'Searching history…');
      timer=setTimeout(load,200);
    }else load();
  }
  branch.onchange=()=>{
    filters.set(page.repo.id,branch.value);
    show(page.repo,page.query);
  };
  more.onclick=()=>{
    if(page.error)show(page.repo,page.query,true);
    else load(true);
  };
  clear.onclick=()=>$('clearSearch').click();
  function prepare(row){
    // A commit can occur on several branches and on several pages. The
    // same repository and tip should always return to the same file.
    const key=row.group+':'+row.tip;
    row.savedViews=saved.get(key)||new Map();
    saved.delete(key);saved.set(key,row.savedViews);
    if(saved.size>80)saved.delete(saved.keys().next().value);
  }
  return {show,prepare,comparison,ready,filters,
    items:()=>[...page.items.values()],get:tip=>page?.items.get(tip)};
}
