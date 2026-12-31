
// A session secret arrives only in the fragment. No token or source in request URLs.
(() => {
  const [ticket,returnView,returnItem,returnMode]=location.hash.slice(1).split('~');
  const resume=ticket?{view:returnView,tree:returnItem,files:returnMode==='files'}:history.state?.route;
  let token = ticket || history.state?.peekcub;
  const managed=!!token?.startsWith('open.')||!!history.state?.managed;
  history.replaceState({peekcub:token,managed}, '', '/');
  const windowID=Array.from(crypto.getRandomValues(new Uint8Array(16)),n=>n.toString(16).padStart(2,'0')).join('');
  const lists=new Map(),visits=new Map();
  const repoModes=new Map(),expandedLive=new Set();
  // Leave recent commits within reach even in a busy repository.
  const livePreview=3;
  const projectInterval=1200;
  let current=resume||{};
  const repos=repositoryIndex((id,mode,origin)=>{
    repoModes.set(id,mode);
    browse(id,'push',origin);
  },saveRepositoryOrder,prepareProject);
  const dashboard=$('dashboard'),searchBox=$('searchReviews');
  let view=null,landing=null,catalogRequest=null,catalogRevision=0;
  let preparedStories=false;
  history.scrollRestoration='manual';
  let active=null, stopped=false, disconnected=false, selection=0;
  let files=null;
  const menu=applicationMenu();
  const hasModal=()=>!!document.querySelector('dialog[open]');
  document.title='PeekCub';

  function state(text, severity='') {
    if($('status').textContent!==text)$('status').textContent=text;
    $('status').dataset.state = severity;
  }

  function message(text, alert=false) {
    if($('liveDetail').textContent!==text)$('liveDetail').textContent=text;
    if(!$('waitingPanel').hidden&&$('waitingStatus').textContent!==text)$('waitingStatus').textContent=text;
    $('liveDetail').title = text;
    $('liveDetail').dataset.alert = alert ? 'yes' : 'no';
  }

  // Supersede reads owned by the current list or reader. Story edits, settings
  // and the folder picker keep their own lifetimes across navigation.
  let reader=new AbortController();
  function cancelReads(){
    reader.abort();
    reader=new AbortController();
  }
  function advanceSelection(){
    selection++;
    cancelReads();
  }
  function readSelection(path,method='GET',version='',force=false,payload=null){
    return request(path,method,version,force,payload,reader.signal);
  }

  async function request(path, method='GET', version='', force=false, payload=null, reading=null, namesOnly=false) {
    const headers={Authorization:'Bearer '+token};
    if(path.startsWith('window/'))headers['X-PeekCub-Window']=windowID;
    if(version)headers['X-PeekCub-Version']=version;
    if(path.endsWith('/view'))headers['X-PeekCub-Delta']='2';
    else if(path==='stories'&&method==='GET')headers['X-PeekCub-Delta']=active||force?'2':'1';
    else if(path==='repositories')headers['X-PeekCub-Catalog']='1';
    else if(namesOnly||path.endsWith('/titles'))headers['X-PeekCub-Delta']='2';
    else if(path.startsWith('worktrees')||path.endsWith('/worktrees'))headers['X-PeekCub-Delta']='1';
    if(force&&path!=='stories')headers['X-PeekCub-Refresh']='1';
    if(payload)headers['Content-Type']='application/json';
    if(path.endsWith('/view')||path.includes('/page/'))headers['X-PeekCub-Scope']=active.scope;
    const picking=path==='open'||path==='repositories/add';
    const timeout=picking?undefined:AbortSignal.timeout(35000);
    const signal=reading&&AbortSignal.any?AbortSignal.any([timeout,reading]):timeout;
    const body=payload?JSON.stringify(payload):undefined;
    // Keepalive requests share a 64 KiB browser budget. A large order has
    // two lists of IDs, so send those as ordinary requests.
    const largeOrder=path==='repositories/order'&&body?.length>60000;
    const response = await fetch('/api/' + path, {
      method, mode: 'same-origin', credentials: 'omit', cache: 'no-store', redirect: 'error',
      referrerPolicy: 'same-origin',
      headers, body, signal,
      keepalive:method==='POST'&&!reading&&!picking&&!largeOrder&&!path.endsWith('/wait')&&path!=='repositories/forget'
    });
    if (response.status === 404) return null;
    if(path.startsWith('repositories/')&&response.status===409)throw Error('Finish the other folder selection first.');
    if(!response.ok&&path.startsWith('repositories/')&&response.status===400){
      const data=await response.json();throw Error(data.error||'Could not save the repository selection.');
    }
    if(!response.ok&&(path.startsWith('stories')||path.startsWith('graph'))&&response.status===400){
      const data=await response.json();throw Error(data.error||'Could not update Stories.');
    }
    if (!response.ok) throw Error('Local request failed');
    return response.json();
  }

  function projectTrees(id,force=false,namesOnly=false){
    return request('repositories/'+id+'/worktrees','GET','',force,null,null,namesOnly);
  }

  // Prepare only the pointed-at project, with no Git commands, watches or
  // counts. Keep a single detached list and share an in-flight request.
  let prepared=null;
  async function prepareProject(repo){
    if(stopped||active||document.hidden||view!=='repos'||repo.loaded||repo.request||
       repo.entry.hidden||repos.get(repo.id)!==repo||prepared?.repo===repo)return;
    const next={repo,request:projectTrees(repo.id,true,true),started:Date.now()};
    prepared=next;
    try{
      const items=await next.request;
      if(prepared!==next||repos.get(repo.id)!==repo)return;
      if(!items?.length){prepared=null;return}
      const members=items.map(({summary,stale,polling,...item})=>createRow(item));
      next.inventory=repos.inventory(members);
      next.order=$('treeSort').value;
      next.rows=arrangeRows(members,next.order);
      next.content=rowContent(next.rows);
    }catch{
      if(prepared===next)prepared=null;
    }
  }
  function takePrepared(repo){
    const next=prepared;
    prepared=null;
    if(!repo||next?.repo!==repo||repo.loaded||showingCommits())return;
    if(next.inventory)Object.assign(repo,next.inventory);
    // An older preview is usable immediately but needs a fresh membership check.
    if(!next.inventory||Date.now()-next.started<projectInterval)repo.firstRequest=next.request;
    return next;
  }

  // Check the first save immediately. Coalesce any burst that follows it
  // while the normal refresh validates the checkout and reads the changes.
  function listListener(){
    let waiting=false,retry=0,nextChange=0;
    return async (path,ids=null)=>{
      if(waiting||stopped||document.hidden||Date.now()<retry)return;
      waiting=true;
      try{
        const signal=await readSelection(path,ids?'POST':'GET','',false,ids);
        if(!signal){retry=Date.now()+1000;return}
        const delay=signal.changed?nextChange-performance.now():0;
        if(delay>0)await new Promise(resolve=>setTimeout(resolve,delay));
        if(signal.changed)nextChange=performance.now()+60;
        if(!stopped&&!document.hidden)return signal;
      }catch(error){if(error.name!=='AbortError')retry=Date.now()+1000}
      finally{waiting=false}
    };
  }

  function readPage(version,number){
    if(active.commit||active.graph&&active.tip)return graphDiff(active,{version,page:number});
    const url=(active.slice?'stories/':'worktrees/')+active.id+'/page/'+number;
    return readSelection(url,'GET',version);
  }

  function graphDiff(row,extra={}){
    return readSelection('graph/diff','POST','',false,{tree:row.id,tip:row.tip,base:row.base,...extra});
  }
  // Defer the divider observer, history controls and date formatter until
  // someone requests the graph, including a browser history restoration.
  let graphView;
  function graph(){
    return graphView??=gitGraph({request,projectTrees,open:openWorktree});
  }
  $('openGraph').onclick=()=>graph().choose(repos,view);
  const startStories=$('startStories');
  startStories.onclick=async()=>{
    const pinned=startStories.getAttribute('aria-checked')!=='true';
    startStories.setAttribute('aria-checked',String(pinned));
    const saved=await savePreference('startup',pinned?'stories':'recent');
    if(startStories.getAttribute('aria-checked')!==String(pinned))return;
    if(!saved){
      startStories.setAttribute('aria-checked',String(!pinned));
      return;
    }
    notify(pinned?'New sessions will open Stories':'New sessions will open your last tab');
  };

  const updates=updateNotice(request,async address=>{
    // Carry only existing opaque IDs across the new local session.
    if(!/^http:\/\/127\.0\.0\.1:\d{1,5}\/#open\.[A-Za-z0-9_-]{43}$/.test(address))return;
    await saving;
    const item=active?.graph||active?.commit?'':active?.id||'';
    location.replace(address+'~'+(view||'')+'~'+item+(active?.scope==='files'?'~files':''));
  });
  let folderDialog=false;
  const stories=storyView({request,readSelection,repos,projectTrees,listen:listListener(),open:openWorktree,
    active:()=>active,visit:()=>current,home,
    showList:()=>browse('stories','open')});
  const commits=commitHistory({request,open:openWorktree,pin:(tree,commit)=>stories.add(tree,null,false,commit),
    canRead:()=>!active&&!stopped&&!document.hidden});
  const showingCommits=()=>!!repos.get(view)&&repoModes.get(view)==='commits';
  const listKey=()=>showingCommits()?view+'-commits':view;
  const dateLabel=new Intl.DateTimeFormat(undefined,{month:'short',day:'numeric',year:'numeric'});
  const timeLabel=new Intl.DateTimeFormat(undefined,{hour:'2-digit',minute:'2-digit'});
  const collator=new Intl.Collator(undefined,{numeric:true,sensitivity:'base'});

  let orderedRows=[];
  function arrangeRows(members,order){
    const field=order==='commit'?'committed':'created';
    const ordered=[...members].sort((a,b)=>{
      const branch=order==='branch'&&collator.compare(a.label,b.label);
      if(branch)return branch;
      const left=a[field],right=b[field];
      if((left==null)!==(right==null))return left==null?1:-1;
      return (order==='oldest'?left-right:right-left)||collator.compare(a.location,b.location);
    });
    for(const row of ordered){
      if(row.dateField===field&&row.timestamp===row[field])continue;
      row.dateField=field;
      row.timestamp=row[field];
      const timestamp=row[field],date=timestamp?new Date(timestamp*1000):null;
      const caption=field==='committed'?'Committed':'Created';
      text(row.date,date?dateLabel.format(date):'Date unavailable');
      text(row.hour,date?timeLabel.format(date):caption);
      row.when.title=date?caption+' '+row.date.textContent+' '+row.hour.textContent:'Creation time unavailable on this filesystem';
    }
    return ordered;
  }
  function rowContent(rows){
    const batch=document.createDocumentFragment();
    for(const row of rows)batch.append(row.entry);
    return batch;
  }
  function orderRows(preview=null){
    const order=$('treeSort').value,list=$('watchList');
    text($('dateCaption'),order==='commit'?'Committed':'Created');
    const ready=preview?.order===order;
    const ordered=ready?preview.rows:arrangeRows(repos.get(view)?.members||[],order);
    if(orderedRows[0]?.group!==ordered[0]?.group){
      list.replaceChildren(ready?preview.content:rowContent(ordered));
    }else ordered.forEach((row,n)=>{
      if(list.children[n]!==row.entry)list.insertBefore(row.entry,list.children[n]||null);
    });
    orderedRows=ordered;
  }

  function describe(row){
    const branch=row.label;
    row.search=[row.project,branch,row.location,row.subject,row.oid].join(' ').toLowerCase();
    text(row.heading,row.subject||(row.committed==null?'':'(no subject)'));
    text(row.branchName,branch);
    text(row.hash,row.oid.slice(0,8));
    // Reserve the commit line while it resolves so later rows stay put.
    row.latest.hidden=!row.oid&&!row.pendingTip;
    row.latest.disabled=!row.oid;
    row.latest.title=['Open latest commit',row.subject,row.oid].join('\n');
    row.latest.setAttribute('aria-label','Open latest commit on '+branch+' · '+row.hash.textContent+' · '+row.heading.textContent);
    row.add.setAttribute('aria-label','Add '+row.project+' · '+branch+' to story');
    row.browse.setAttribute('aria-label','Browse all files in '+row.project+' · '+branch);
    row.node.title='Open worktree\n'+row.location;
    row.node.setAttribute('aria-label',['Open worktree',row.project,branch,row.location,row.count.textContent,
      row.delta.hidden?'':row.summary.added+' additions, '+row.summary.removed+' deletions',
      row.issue.textContent].filter(Boolean).join(' · '));
  }

  const hideClean=$('hideClean');
  let saving=Promise.resolve();
  function preferenceWarning(){
    $('preferenceNotice').hidden=false;
    $('preferenceNotice').textContent='Could not access your saved settings. Changes may only last for this session.';
  }
  function savePreference(field,value){
    saving=saving.then(()=>request('preferences/'+field+'/'+value,'POST')).catch(preferenceWarning);
    return saving;
  }
  function saveRepositoryOrder(change){
    // Serialize rapid clicks with settings writes. Discard catalog reads
    // that started before the edit or while it was still being written.
    catalogRevision++;
    const write=saving.then(()=>request('repositories/order','POST','',false,change))
      .finally(()=>{catalogRevision++});
    saving=write.catch(()=>{
      // A conflicting edit in another window needs the latest catalog.
      if(view==='repos')poll();
    });
    return write;
  }

  // Browser history only carries opaque IDs. A fresh visit can reuse a tab's
  // last search, but Back and Forward restore the specific visit we left.
  function route(push=false,parent=null){
    const key=(current.key??0)+(push?1:0);
    current={key,view,mode:repoModes.get(view),tree:active?.graph||active?.commit?null:active?.id,
      graph:active?.graph?active.group:null,files:active?.scope==='files',parent};
    history[push?'pushState':'replaceState']({peekcub:token,managed,route:current},'', '/');
    if(push){
      // A new branch of history drops Forward entries. Release their controls
      // and any earlier visits that have fallen outside the browser's history.
      for(const prior of visits.keys()){
        if(prior>=key||prior<=key-history.length)visits.delete(prior);
      }
    }
  }
  function rememberList(origin){
    const list={query:searchBox.value,scroll:dashboard.scrollTop};
    if(showingCommits())list.ref=commits.filters.get(view)||'';
    lists.set(listKey(),list);
    const slice=origin?.closest('.sliceLine')?.dataset.key;
    visits.set(current.key,{list,origin:slice?null:origin,slice,sort:$('treeSort').value,hideClean:hideClean.checked});
  }
  function listTitle(id){
    return repos.get(id)?.name||(id==='stories'?'Stories':'Repositories');
  }
  function backLabel(button,title){
    button.title='Back to '+title+' (Esc)';
    button.setAttribute('aria-label','Back to '+title);
  }
  function presentList(){
    const repo=repos.get(view),index=view==='repos';
    const story=view==='stories';
    const history=showingCommits();
    dashboard.dataset.mode=history?'commits':'trees';
    $('repoViews').hidden=!repo;
    $('filesTab').hidden=repo?.members.length!==1;
    $('commitsTab').setAttribute('aria-pressed',String(history));
    $('treesTab').setAttribute('aria-pressed',String(!history));
    $('liveHeading').hidden=!history||!repo?.members.length;
    if(!history||!repo.members.length)commits.show(null);
    const title=listTitle(view);
    dashboard.dataset.view=repo?'repo':view;
    text($('listTitle'),title);
    $('listTitle').title=title;
    if(!active)document.title=title+' · PeekCub';
    const path=$('projectPath');
    $('openGraph').disabled=!repos.size;
    $('openGraph').title=repo?'Git graph · '+repo.name:'Browse commits and branches';
    path.hidden=!repo;
    $('backRepos').hidden=!repo&&!current.parent;
    backLabel($('backRepos'),listTitle(current.parent));
    text(path,repo?.location||'');
    path.title=path.textContent;
    $('browseNav').hidden=false;
    $('browseRepos').setAttribute('aria-pressed',String(index||!!repo));
    $('browseStories').setAttribute('aria-pressed',String(story));
    $('stories').hidden=$('newStory').hidden=!story;
    openRepo.hidden=!folderDialog||(story&&!!repos.size);
    savedRepos.hidden=!index||!folderDialog&&!repos.hasSaved;
    const label=index?'Add repositories':'Open folder';
    text(openRepo.lastElementChild,label);
    openRepo.setAttribute('aria-label',label);
    setIcon(openRepo.firstElementChild,index?'plus':'folder');
    text($('emptyRepoHint'),folderDialog?'Choose a Git repository or a parent folder to add several at once.':
      'Pass one or more checkout paths when starting PeekCub.');
    $('repoList').hidden=!index;
    $('emptyOpen').hidden=!folderDialog;
    $('watchList').hidden=index||story;
    $('tableHead').hidden=$('cleanFilter').hidden=$('worktreeSort').hidden=index||story||history||!repo?.loaded;
    $('searchBox').hidden=!repos.count&&!story;
    searchBox.maxLength=history?200:524288;
    searchBox.placeholder=story?'Find stories or slices':index?'Find repositories':history?'Find commits or files':
      'Find branches, commits or paths';
    searchBox.title=history?'Find a commit, branch, author or file':index?'Find repositories or paths':searchBox.placeholder;
    searchBox.setAttribute('aria-label',searchBox.title);
  }

  function filterRows(){
    if(!view||stopped)return;
    const query=searchBox.value.toLowerCase().trim(),terms=query.split(/\s+/);
    if(view==='stories'){
      $('watchTable').hidden=$('watchLegend').hidden=true;
      stories.filter(query);
      return;
    }
    const repo=repos.get(view),index=view==='repos';
    const loading=repo&&!repo.loaded;
    $('discovering').hidden=!loading;
    text($('discoveryLabel'),disconnected?'Could not open this repository. Retrying…':
      showingCommits()?'Opening repository…':'Finding worktrees…');
    if(loading){
      $('watchTable').hidden=false;
      $('noTrees').hidden=$('noResults').hidden=$('watchLegend').hidden=true;
      text($('total'),'');
      return;
    }
    const history=showingCommits()&&!!repo.members.length;
    if(history)commits.show(repo,searchBox.value.trim());
    const preview=history&&!query&&!expandedLive.has(view);
    let shown=0,checking=0,matched=0;
    const size=index?repos.count:orderedRows.length;
    if(index)shown=repos.filter(terms);
    else for(const row of orderedRows){
      const matches=terms.every(word=>row.search.includes(word));
      if(matches&&row.matches===false&&Date.now()-row.lastCheck>=2000)row.lastCheck=0;
      row.matches=matches;
      const s=row.summary;
      const clean=s.state==='clean'&&!s.skipped;
      const pending=s.state==='checking'||(clean&&!row.lastCheck);
      // The worktree is already usable. Only the commit preview needs
      // positive evidence of uncommitted changes before including it.
      const visible=matches&&(history?!pending&&!clean:!hideClean.checked||!clean);
      if(visible)shown++;
      const hidden=!visible||preview&&shown>livePreview;
      if(matches){
        matched++;
        if(pending)checking++;
      }
      if(hidden&&row.entry.contains(document.activeElement))searchBox.focus({preventScroll:true});
      if(row.entry.hidden!==hidden)row.entry.hidden=row.node.hidden=hidden;
    }
    const total=$('total');
    text(total,query||(!index&&(history||hideClean.checked))?shown+' / '+size:String(size));
    total.dataset.single=size===1?'yes':'no';
    $('watchLegend').hidden=history||index||!size;
    if(!$('watchLegend').hidden)worktreeTotals();
    const hideLive=history&&!!query&&!shown&&!checking;
    $('liveHeading').hidden=!history||hideLive;
    text($('liveCount'),String(shown));
    text($('liveStatus'),checking?'Checking '+checking+'…':'');
    const expand=$('expandLive');
    expand.hidden=!history||!!query||shown<=livePreview;
    expand.setAttribute('aria-expanded',String(expandedLive.has(view)));
    text(expand,preview?'Show all '+shown:'Show fewer');
    $('watchTable').hidden=hideLive||index&&!!shown;
    $('noTrees').hidden=!!size;
    text($('emptyListTitle'),index?'No repositories found':'No available worktrees');
    $('noResults').hidden=!size||!!shown;
    text($('checked'),disconnected?'Showing last results':checking?'Checking '+checking+'…':'Auto-refresh on');
    text($('emptyReason'),disconnected?'Unable to check for changes.':index?'No matching repositories.':
      !matched?'No matching worktrees.':checking?'Checking for changes…':
      query?'All matching worktrees are clean.':'All worktrees are clean.');
    setIcon($('emptyIcon'),disconnected?'alert':!matched?'search':checking?'refresh':'checkCircle');
    $('showClean').hidden=index||!matched||!!checking;
    $('clearSearch').hidden=!query;
  }

  function worktreeTotals(){
    const totals=$('worktreeTotals');
    totals.hidden=true;
    if(disconnected)return;
    let changed=0,added=0,removed=0;
    for(const row of orderedRows){
      if(!row.matches)continue;
      const data=row.summary;
      if(!row.lastCheck||data.skipped||data.blocked)return;
      if(data.state==='clean')continue;
      if(data.state!=='changed')return;
      changed++;
      added+=data.added;
      removed+=data.removed;
    }
    if(!changed)return;
    text($('changedTrees'),changed+' changed');
    stats($('treeDelta'),added,removed);
    totals.hidden=false;
  }

  function browse(next,how='push',source=null){
    if(stopped||active)return;
    clearTimeout(searchTimer);
    const previous=view,restoring=how==='restore';
    if(previous===next&&!restoring){
      if(how==='open'){
        searchBox.value='';
        filterRows();
        dashboard.scrollTop=0;
        checkVisible();
      }
      return;
    }
    if(!restoring){
      const folder=how==='open'&&repos.get(next);
      rememberList(folder?$('openRepo'):source||document.activeElement);
    }
    if(previous!==next)advanceSelection();
    view=next;
    const preview=takePrepared(repos.get(next));
    disconnected=false;
    if(!restoring)route(how!=='replace',how==='replace'?null:previous);
    if(view==='stories')stories.refresh();
    const visit=restoring&&visits.get(current.key);
    const saved=visit?.list||(how!=='open'&&lists.get(listKey()));
    if(visit?.list&&repos.get(view)){
      hideClean.checked=visit.hideClean;
      if($('treeSort').value!==visit.sort){
        $('treeSort').value=visit.sort;
      }
    }
    orderRows(preview);
    if(saved?.ref!=null)commits.filters.set(view,saved.ref);
    searchBox.value=saved?.query||'';
    $('watchNotice').textContent='';
    presentList();
    filterRows();
    dashboard.scrollTop=saved?.scroll||0;
    if(!restoring)poll();
    const origin=stories.get(visit?.slice)?.node||visit?.origin||(view==='repos'&&repos.get(previous)?.node);
    const deviceKeyboard=matchMedia('(pointer: coarse)').matches;
    const fallback=$('searchBox').hidden||deviceKeyboard?$('listTitle'):searchBox;
    // Reviewing the last pending slice removes its Review next action.
    const target=origin?.hidden?origin.closest('.storyHeading')?.querySelector('.storyTitle'):origin;
    const focus=target?.isConnected&&target.getClientRects().length?target:fallback;
    focus.focus({preventScroll:true});
    if(visit?.stepped&&focus===origin)focus.scrollIntoView({block:'nearest'});
    if(showingCommits()&&orderedRows.length&&saved&&(!origin?.isConnected||dashboard.scrollTop<saved.scroll)){
      const entry=current;
      commits.ready().then(ready=>{
        if(!ready||current!==entry||active||document.activeElement!==focus)return;
        dashboard.scrollTop=saved.scroll;
        const result=commits.get(origin?.dataset.oid)?.node;
        result?.focus({preventScroll:true});
        if(visit?.stepped)result?.scrollIntoView({block:'nearest'});
      });
    }
  }

  function restore(target){
    if(stopped||!view)return;
    for(const dialog of document.querySelectorAll('dialog[open]'))dialog.close();
    if(active)leaveDetail();
    else rememberList(document.activeElement);
    current=target||{};
    const next=target?.view;
    if(repos.get(next))repoModes.set(next,target.mode||'trees');
    browse(next==='stories'||repos.get(next)?next:'repos','restore');
    const row=view==='stories'?stories.get(target?.tree):visits.get(current.key)?.commit||orderedRows.find(r=>r.id===target?.tree);
    if(repos.get(target?.graph))graph().start(repos.get(target.graph),false);
    else if(row&&(row.slice||view===row.group))openWorktree(row,false);
    else poll();
  }
  addEventListener('popstate',event=>restore(event.state?.route));
  function back(){
    if(current.parent&&history.length>1)history.back();
    else if(active)home();
    else if(repos.get(view))browse('repos','replace');
  }
  function chooseList(next){
    landing=next;
    savePreference('landing',next);
    if(view!==next)browse(next);
  }
  $('browseRepos').onclick=()=>chooseList('repos');
  $('browseStories').onclick=()=>chooseList('stories');
  $('backRepos').onclick=back;

  function chooseMode(mode){
    if(!repos.get(view)||active||showingCommits()===(mode==='commits'))return;
    rememberList(document.activeElement);
    repoModes.set(view,mode);
    route(false,current.parent);
    const previous=lists.get(listKey());
    searchBox.value=previous?.query||'';
    $('watchNotice').textContent='';
    presentList();
    filterRows();
    dashboard.scrollTop=previous?.scroll||0;
    checkVisible();
  }
  $('commitsTab').onclick=()=>chooseMode('commits');
  $('treesTab').onclick=()=>chooseMode('trees');
  $('filesTab').onclick=()=>{
    const members=repos.get(view)?.members;
    if(members?.length===1)openWorktree(members[0],true,$('filesTab'),true);
  };
  $('expandLive').onclick=()=>{
    if(expandedLive.has(view))expandedLive.delete(view);
    else expandedLive.add(view);
    filterRows();
  };

  function setFilter(){
    savePreference('hideClean',hideClean.checked?'1':'0');
    filterRows();
  }
  hideClean.onchange=setFilter;
  $('showClean').onclick=()=>{
    if(showingCommits())chooseMode('trees');
    hideClean.checked=false;
    setFilter();
    hideClean.focus();
  };

  let filterFrame=0;
  function paintRow(row,s,batch=false){
    // A completed check can make the row current even when its contents
    // have the same version. Recount at most once per animation frame.
    if(!batch&&s.state!=='checking'&&!active&&!filterFrame){
      filterFrame=requestAnimationFrame(()=>{
        filterFrame=0;
        if(!active)filterRows();
      });
    }
    const previous=row.summary;
    if(s.version&&s.version===previous?.version&&s.state===previous.state&&s.blocked===previous.blocked)return;
    if(typeof s.binding==='string')row.label=s.binding||'Detached HEAD';
    row.node.dataset.state=s.state;
    row.delta.hidden=s.state!=='changed';
    if(!row.delta.hidden){
      if(s.added!==row.summary?.added||s.removed!==row.summary?.removed){
        stats(row.delta,s.added,s.removed);
        row.bar.replaceWith(row.bar=changeBar(s.added,s.removed));
      }
    }
    row.bar.hidden=row.delta.hidden;
    row.issue.textContent=s.reason||(s.blocked?s.blocked+' blocked':s.indexOnly?'Staged only':
      s.state==='checking'?'Checking…':s.state==='clean'?'Clean':'');
    row.count.textContent=s.count?s.count+(s.count===1?' file':' files'):'';
    row.summary=s;
    describe(row);
    if(row===active)liveTitle(row);
  }

  function liveTitle(row){
    $('liveBar').toggleAttribute('data-commit',!!row.commit);
    text($('liveName'),row.project);
    $('liveName').title=row.location;
    // Two ranges can end at the same commit. Bind the button to this slice.
    if(row.slice||$('liveBranch').textContent!==row.label){
      const label=el('span');
      label.append(stories.revision(1,row.label));
      $('liveBranch').replaceChildren(icon(row.tip?'commit':'branch'),label);
      $('liveBranch').title=row.label;
      document.title=row.label+' · PeekCub';
    }
  }

  function createRow(item){
    const row={...item,node:el('button','watchRow'),heading:el('span','watchLabel'),
      hint:el('span','watchHint'),issue:el('span','watchIssue'),count:el('span','fileTotal'),
      when:el('span','treeDate'),date:el('span'),hour:el('small'),
      branchName:el('span','treeBranch'),hash:el('span','treeHash'),
      delta:el('span','numstat'),bar:el('span','barStats')};
    const open=el('span','watchOpen'),glyph=el('span','watchIcon'),target=el('span','watchTarget');
    glyph.append(icon('branch'));
    const meta=el('span','treeMeta');
    meta.append(row.branchName);
    row.latest=el('button','treeCommit');
    row.latest.append(icon('commit'),row.hash,row.heading);
    row.latest.onclick=()=>openWorktree(commits.comparison(row,row.oid,row.subject,row.latest));
    target.append(meta,row.hint);
    row.when.append(row.date,row.hour);
    open.append(glyph,target);
    const numbers=el('span','watchStats');
    numbers.append(row.issue,row.count,row.delta,row.bar);
    row.node.append(open,numbers,row.when,icon('right'));
    row.node.onclick=()=>openWorktree(row);
    row.entry=el('div','worktreeEntry');
    row.add=el('button','tool addToStory');
    row.add.type='button';
    row.add.title='Add to story';
    row.add.append(icon('addStory'),el('span','','Add to story'));
    row.add.onclick=()=>stories.add(row);
    row.browse=el('button','tool browseFiles');
    row.browse.title='Browse all files in this worktree';
    row.browse.append(icon('folder'),el('span','','All files'));
    row.browse.onclick=()=>openWorktree(row,true,row.browse,true);
    const actions=el('div','treeActions');
    actions.append(row.add,row.browse);
    row.entry.append(row.node,actions,row.latest);
    paintRow(row,{state:'checking'});
    return row;
  }

  let sequence=[];
  function commitResults(){
    const live=orderedRows.filter(item=>!item.node.hidden);
    const history=commits.items();
    return searchBox.value.trim()?[...history,...live]:[...live,...history];
  }
  function collectResults(row){
    sequence=commitResults();
    // Forward may refer to a row from an earlier render of this page.
    if(row.commit){
      const index=sequence.findIndex(r=>r.commit&&r.tip===row.tip);
      if(index>=0)sequence[index]=row;
    }
    if(!sequence.includes(row))sequence=[];
    showSteps(row);
  }
  function showSteps(row){
    const index=sequence.indexOf(row);
    $('resultSteps').hidden=index<0||sequence.length<2;
    text($('resultPosition'),(index+1)+' / '+sequence.length);
    $('previousResult').disabled=index<=0;
    $('nextResult').disabled=index<0||index===sequence.length-1;
  }
  function step(by){
    const row=sequence[sequence.indexOf(active)+by];
    if(row)openWorktree(row);
  }
  $('previousResult').onclick=()=>step(-1);
  $('nextResult').onclick=()=>step(1);

  function openWorktree(row,push=true,origin=row.node,browseFiles=false){
    const switching=active?.slice&&row.slice||active?.graph&&row.graph||active&&sequence.includes(row);
    if(stopped||active&&!switching)return;
    const browsing=!row.tip&&!row.graph&&!row.commit&&(browseFiles||(!push&&current.files)||
      (switching&&active.scope==='files'&&row.slice));
    clearTimeout(searchTimer);
    if(switching){
      if(Diff.hasData())active.savedViews.set(active.scope,Diff.memory());
      Diff.reset();
      const list=visits.get(current.key-1);
      if(list&&sequence.includes(row)){
        list.origin=row.commit?commits.get(row.tip)?.node:row.node;
        list.stepped=true;
      }
    }else{
      if(push)rememberList(origin);
      if(showingCommits()&&!row.graph&&!browsing){
        collectResults(row);
        commits.ready().then(ready=>{
          if(ready&&active===row)collectResults(row);
        });
      }
    }
    if(row.commit)commits.prepare(row);
    active=row;
    advanceSelection();
    const historyScope=push?null:visits.get(current.key)?.scope;
    row.scope=browsing?'files':(row.graph||switching?row.scope:historyScope)||'saved';
    if(!browsing&&row.scope==='files')row.scope='saved';
    if(push)route(!switching,switching?current.parent:view);
    row.savedViews??=new Map();
    row.version='';
    showScope(row);
    liveTitle(row);
    const from=view==='stories'?'Stories':view==='repos'?'Repositories':showingCommits()?'Commits':'Worktrees';
    text($('backHome').lastElementChild,from);
    backLabel($('backHome'),from);
    stories.bar(row);
    showSteps(row);
    if(!switching)$('backHome').focus();
    if(row.empty){
      waiting(row.label,'Choose a commit or change the filters','branch');
      state('History');
      message(row.label);
      return;
    }
    state('Opening');
    details(row);
  }

  function leaveDetail(){
    const row=active;
    visits.set(current.key,{scope:row.scope,commit:row.commit?row:null});
    sequence=[];
    $('resultSteps').hidden=true;
    advanceSelection();
    if(Diff.hasData())row.savedViews.set(row.scope,Diff.memory());
    if(row.graph)graph().close();
    active=null;
    files=null;
    $('worktreeViews').hidden=true;
    stories.bar(null);
    Diff.reset();
    setMode('home');
    state('Live','ok');
    for(const item of orderedRows){
      if(item===row)item.lastCheck=row.scope==='saved'?Date.now():0;
      else if(Date.now()-item.lastCheck>=2000)item.lastCheck=0;
    }
    $('liveName').textContent='';
    $('liveBranch').replaceChildren();
    message('');
  }

  // Direct launches and a disappearing checkout have no usable destination
  // to push. Replace this entry with its list.
  function home(note=''){
    leaveDetail();
    route();
    browse(view,'restore');
    $('watchNotice').textContent=note;
    if(!stopped)poll();
  }

  function showScope(row){
    const browsing=row.scope==='files';
    $('worktreeViews').hidden=!!(row.tip||row.graph||row.commit);
    $('changesView').setAttribute('aria-pressed',String(!browsing));
    $('allFiles').setAttribute('aria-pressed',String(browsing));
    $('compare').hidden=true;
    $('compare').value=browsing?'saved':row.scope;
    const visit=selection;
    files=browsing?worktreeFiles(row,{request:readSelection,cancelReads,home,state,message,
      current:()=>active===row&&selection===visit&&!stopped&&!hasModal()}):null;
    waiting(browsing?'Opening files…':'Opening diff…','Reading saved files');
  }

  function changeScope(scope){
    if(!active||scope===active.scope)return;
    const wasFiles=active.scope==='files',browsing=scope==='files';
    if(browsing)active.comparison=active.scope;
    const previous=Diff.hasData()?Diff.memory():null;
    if(previous){
      active.savedViews.set(active.scope,previous);
      if(!active.savedViews.has(scope)){
        const {path,listOpen,grouped,hideTests,hideDeleted}=previous;
        active.savedViews.set(scope,browsing||wasFiles?{path}:{path,listOpen,grouped,hideTests,hideDeleted});
      }
    }
    advanceSelection();
    active.scope=scope;
    active.version='';
    if(active.slice)stories.bar(active);
    Diff.reset();
    showScope(active);
    if(browsing||wasFiles)route(false,current.parent);
    details(active);
  }
  $('allFiles').onclick=()=>changeScope('files');
  $('changesView').onclick=()=>changeScope(active.comparison||'saved');
  $('compare').onchange=()=>changeScope($('compare').value);

  // A notification wakes the open diff between ticks. The ordinary refresh
  // timer takes over on unsupported filesystems or after a failed wait.
  async function watchChanges(row,visit){
    if(row.waiting===visit||row.pollOnly===visit)return;
    row.waiting=visit;
    const current=()=>active===row&&visit===selection&&row.version&&!stopped&&!document.hidden&&!hasModal();
    const path=(row.slice?'stories/':'worktrees/')+row.id+'/wait';
    try{
      if(!current())return;
      const ready=await readSelection(path,'GET',row.version);
      if(ready===null){row.pollOnly=visit;return}
    }catch{
      return;
    }finally{
      if(row.waiting===visit)row.waiting=null;
    }
    // A timeout still checks the session and any other tab's new version.
    if(current())details(row);
  }

  async function details(row,force=false){
    if(row.scope==='files')return files.refresh(force);
    const immutable=row.commit||row.graph&&row.tip;
    const paused=()=>hasModal()&&!immutable;
    if(row.empty||row.loading===selection||paused())return;
    const visit=selection;
    row.loading=visit;
    try{
      const response=immutable?await graphDiff(row):await readSelection((row.slice?'stories/':'worktrees/')+row.id+'/view','GET',row.version,force);
      if(stopped||active!==row||visit!==selection||paused())return;
      if(!response&&row.graph)throw Error('Worktree unavailable. Refresh the graph.');
      if(!response){home(row.slice?'Slice no longer available.':'Worktree no longer available.');return}
      const {model:snapshot,...s}=response;
      if(row.live&&typeof s.head==='string'&&(s.head!==row.live.oid||s.binding!==row.live.binding)){
        row.stale=true;
        Diff.reset();
        $('compare').hidden=true;
        waiting('Worktree moved','Refresh the graph to see the current branch.','alert');
        state('Paused','error');
        message('Worktree moved · Refresh the graph (R)',true);
        return;
      }
      if(!row.graph&&!row.commit&&!row.slice&&row.scope==='saved')paintRow(row,s);
      if(!row.tip&&s.staged!=null){
        if(!s.staged&&row.scope!=='saved'){
          changeScope('saved');
          notify('Nothing staged · Showing all changes');
          return;
        }
        $('compare').hidden=!s.staged;
        text($('compare').options[1],(row.slice?'Base to index':'Staged')+' ('+s.staged+')');
      }
      if(s.state==='clean'){
        if(Diff.hasData())Diff.reset();
        row.savedViews.delete(row.scope);
        // A list check can cache counts for a clean worktree. Only the full
        // comparison has a version the notification endpoint understands.
        row.version=!immutable&&!row.tip&&/^[0-9a-f]{64}$/.test(s.version)?s.version:'';
        const heading=row.scope==='unstaged'?'No unstaged changes':
          immutable?'No file changes':row.slice?'No changes in this slice':s.tip?'No changes against HEAD':'No changes yet';
        const panel=$('waitingPanel');
        if(panel.hidden||panel.querySelector('h1').textContent!==heading){
          waiting(heading,row.tip?'Empty comparison':'Watching for saves','checkCircle');
        }
      }else if(snapshot){
        try{
          Diff.load(snapshot,row.savedViews.get(row.scope));
        }catch(error){
          row.version='';
          throw error;
        }
        row.version=s.version;
      }else if(s.state!=='changed'){
        if(Diff.hasData())row.savedViews.set(row.scope,Diff.memory());
        Diff.reset();row.version='';
        if(row.slice)stories.sync(row,s);
        waiting(row.slice?'Slice unavailable':'Diff unavailable','Retrying…','alert');
        state('Paused','error');
        message(s.reason||'Refreshing worktree…',true);
        return;
      }
      if(row.slice)stories.sync(row,s);
      if(!row.tip&&row.version)watchChanges(row,visit);
      if(s.blocked){
        state('Incomplete','error');
        message(s.blocked+(s.blocked===1?' file blocked':' files blocked')+' · Select a blocked path for details',true);
        return;
      }
      if(immutable){
        state('Commit','ok');
        message(row.label);
        return;
      }
      const head=s.tip?'HEAD '+s.tip:'';
      if(row.slice){
        state(row.tip?'Pinned':'Live','ok');
        const start=row.initial?'Empty tree':row.baseline.slice(0,8);
        const staged=row.initial?'Empty tree to index':'Starting commit to index';
        message(row.scope==='staged'?staged:row.scope==='unstaged'?'Index to worktree':s.state==='clean'?
          row.tip?'This commit has no file changes.':'Saved changes appear automatically. No commit needed.':
          row.tip?'Pinned commit · '+s.tip:s.indexOnly?'Index changes only':['Tracking from '+start,head].filter(Boolean).join(' · '));
        return;
      }
      state('Live','ok');
      if(row.scope==='staged')message(['Staged changes',head].filter(Boolean).join(' · '));
      else if(s.indexOnly)message(s.tip?'Staged only · Saved files match HEAD':'Staged changes only',true);
      else if(s.state==='clean')message(row.scope==='unstaged'?'Choose All changes to see staged edits.':
        'Saved changes appear automatically. No commit needed.');
      else message([row.scope==='unstaged'?'Unstaged':s.staged&&s.staged+' staged',s.untracked&&s.untracked+' new',
        head].filter(Boolean).join(' · '));
    }catch(error){
      if(active===row&&visit===selection&&(row.graph||row.commit)){
        row.version='';
        waiting('Diff unavailable',error.message,'alert');
        state('Paused','error');
        message(error.message,true);
        return;
      }
      if(active===row&&visit===selection){
        state('Reconnecting…','error');
        message('Refresh failed · Retrying…',true);
      }
    }finally{
      if(visit===row.loading)row.loading=null;
    }
  }

  async function summary(row,force=false){
    const binding=row.binding,oid=row.oid,visit=selection,pending=row.pendingTip;
    const wanted=data=>!stopped&&view===row.group&&visit===selection&&row!==active&&row.binding===binding&&
      (row.oid===oid||pending&&data?.head===row.oid)&&orderedRows.includes(row);
    row.busy=true;
    try{
      const data=await readSelection('worktrees/'+row.id,'GET','',force);
      if(wanted(data)){
        row.lastCheck=Date.now();
        paintRow(row,data||{state:'unavailable',reason:'Refreshing…'});
      }
    }catch{
      if(wanted())paintRow(row,{state:'unavailable',reason:'Retrying…'});
    }finally{row.busy=false}
  }

  // Discovery has its own request. Even a long count must not prevent a new
  // checkout from being listed. Refill the bounded queue with new rows first.
  let checks=0,queue=[];
  function checkVisible(force=false){
    if(active||stopped||!repos.get(view))return;
    const now=Date.now();
    if(force)for(const row of orderedRows)if(row.matches)row.force=true;
    queue=orderedRows.filter(row=>row.matches&&!row.busy&&(row.force||!row.lastCheck||now-row.lastCheck>2300));
    queue.sort((a,b)=>(a.lastCheck||0)-(b.lastCheck||0)).reverse();
    while(queue.length&&checks<3)worker();
  }
  async function worker(){
    checks++;
    try{
      while(queue.length&&!active&&!stopped&&!document.hidden){
        const row=queue.pop();
        if(view!==row.group||!row.matches)continue;
        const force=!!row.force;
        row.force=false;
        await summary(row,force);
        if(row.group===view)watchProject(repos.get(view));
        if(row.force&&view===row.group)checkVisible();
        if(!preparedStories&&row.primary&&view===row.group&&!active&&!stopped){
          preparedStories=true;
          readSelection('stories/prepare','POST','',false,[row.id]).catch(()=>{});
        }
      }
    }finally{checks--}
  }

  async function watchProject(repo){
    if(!repo||active||stopped||repo.request||repos.get(view)!==repo)return;
    if(!repo.members.length)return;
    repo.listen??=listListener();
    const signal=await repo.listen('repositories/'+repo.id+'/wait');
    if(!signal||active||repos.get(view)!==repo)return;
    if(signal.changed)poll();
    else watchProject(repo);
  }

  async function loadTitles(repo){
    const members=repo.members;
    if(repo.readingTitles||!members.some(row=>row.pendingTip||row.oid&&row.committed==null))return;
    repo.readingTitles=true;
    try{
      const titles=await readSelection('repositories/'+repo.id+'/titles');
      if(stopped||!titles||members!==repo.members)return;
      let moved=false;
      for(const row of members){
        const title=titles[row.id];
        if(!title)continue;
        if(!row.pendingTip&&row.oid===title.oid&&row.committed===title.committed&&row.subject===title.subject)continue;
        // The graph already read Git directly. Learning a tip for the first
        // time isn't a new commit and mustn't restart a pending search.
        const changed=row.tipKnown&&row.oid!==title.oid;
        if(changed)moved=true;
        if((changed||row.summary.head!==undefined)&&row.summary.head!==title.oid){
          row.lastCheck=0;
          paintRow(row,{state:'checking'},true);
        }
        row.tipKnown=true;
        row.pendingTip=false;
        Object.assign(row,title);
        describe(row);
      }
      if(moved)repo.signature=repos.signature(members);
      if(view!==repo.id||active)return;
      if($('treeSort').value==='commit')orderRows();
      filterRows();
      checkVisible();
    }catch{/* The branch and its diff remain usable. Retry missing titles next poll. */}
    finally{
      repo.readingTitles=false;
      if(!active&&!stopped&&view===repo.id&&members!==repo.members)loadTitles(repo);
    }
  }

  function syncRows(repo,items,force){
    const previous=new Map(repo.members.map(row=>[row.id,row])),members=[];
    let changed=!repo.loaded,countsChanged=disconnected;
    for(const {summary:recent,stale,polling,...item} of items){
      let row=previous.get(item.id);
      previous.delete(item.id);
      if(!row){
        row=createRow(item);
        changed=true;
      }else if(row.oid!==item.oid||row.label!==item.label||row.created!==item.created||row.binding!==item.binding){
        changed=true;
        row.lastCheck=0;
        Object.assign(row,item);
        paintRow(row,{state:'checking'},true);
      }else if(row.committed==null&&item.committed!=null){
        changed=true;
        row.committed=item.committed;
        row.subject=item.subject;
        describe(row);
      }
      if(row.pendingTip!==!!item.pendingTip){
        row.pendingTip=!!item.pendingTip;
        describe(row);
      }
      if(!row.pendingTip||row.oid)row.tipKnown=true;
      members.push(row);
      // A slow batch can span many discovery polls. Keep the age of
      // completed checks so untouched rows stay ahead of repeat reads.
      const inProgress=polling&&checks&&!force;
      if((disconnected||stale&&!inProgress)&&row.lastCheck){
        row.lastCheck=0;
        countsChanged=true;
      }
      if(!recent)continue;
      if(!row.lastCheck)countsChanged=true;
      row.lastCheck=Date.now();
      if(recent.version!==row.summary?.version||recent.state!==row.summary?.state||recent.blocked!==row.summary?.blocked){
        countsChanged=true;
        paintRow(row,recent,true);
      }
    }
    disconnected=false;
    for(const row of previous.values())row.entry.remove();
    if(previous.size||changed){
      Object.assign(repo,repos.inventory(members));
      orderRows();
      presentList();
      filterRows();
    }else if(countsChanged)filterRows();
  }

  let pendingLanding=null;
  function restoreLanding(){
    const repo=repos.get(view);
    if(repo&&resume?.mode)repoModes.set(view,resume.mode);
    presentList();
    filterRows();
    if(repo&&!repo.loaded){
      pendingLanding=current;
      return;
    }
    pendingLanding=null;
    const row=view==='stories'?stories.get(resume?.tree):orderedRows.find(r=>r.id===resume?.tree);
    if(repos.get(resume?.graph))graph().start(repos.get(resume.graph),false);
    else if(row&&(row.slice||view===row.group))openWorktree(row,false);
    const parent=resume?.parent==='all'?'repos':resume?.parent;
    route(false,parent);
  }

  async function refreshProject(repo,force){
    if(repo.request){
      if(force)repo.again=true;
      return;
    }
    repo.request=repo.firstRequest||projectTrees(repo.id,force||!repo.loaded,!showingCommits());
    repo.firstRequest=null;
    try{
      const items=await repo.request;
      if(stopped||active||repos.get(view)!==repo)return;
      if(!items?.length){
        browse('repos','replace');
        text($('watchNotice'),'Repository unavailable. Check the checkout and its Git settings.');
        return;
      }
      syncRows(repo,items,force);
      if(current===pendingLanding)restoreLanding();
      if(active)return;
      state('Live','ok');
      loadTitles(repo);
      checkVisible(force);
    }catch{
      if(!stopped&&!active&&repos.get(view)===repo)reconnect();
    }finally{
      repo.request=null;
      const again=repo.again;
      repo.again=false;
      if(again&&!active&&!stopped&&repos.get(view)===repo)poll(true);
      else watchProject(repo);
    }
  }

  function reconnect(){
    disconnected=true;
    state('Reconnecting…','error');
    if(!view)text($('discoveryLabel'),'Could not load repositories. Retrying…');
    else filterRows();
  }
  async function poll(force=false){
    if(stopped||document.hidden||active)return;
    const repo=repos.get(view);
    if(repo)return refreshProject(repo,force);
    if(catalogRequest)return;
    const origin=current,revision=catalogRevision;
    catalogRequest=request('repositories');
    try{
      const data=await catalogRequest;
      if(stopped||active||current!==origin||catalogRevision!==revision)return;
      repos.sync(data.repositories||data,data.saved,data.layout);
      text($('repoWarning'),data.warning||'');
      $('repoWarning').hidden=!data.warning;
      disconnected=false;
      if(!view){
        const preferred=resume?.view;
        const initial=repos.count===1&&repos.size&&!repos.hasSaved?repos.all()[0].id:'repos';
        view=preferred?(preferred==='stories'||repos.get(preferred)?preferred:'repos'):landing||initial;
        if(view==='stories')await stories.refresh();
        restoreLanding();
        if(repos.get(view))return refreshProject(repos.get(view),force);
      }else{
        presentList();
        filterRows();
      }
      if(!active)state('Live','ok');
    }catch{
      if(!stopped&&!active&&current===origin)reconnect();
    }finally{
      catalogRequest=null;
      if(revision!==catalogRevision)poll();
    }
  }
  $('treeSort').onchange=()=>{
    orderRows();
    savePreference('sort',$('treeSort').value);
  };
  let searchTimer;
  function search(){
    if(showingCommits())dashboard.scrollTop=0;
    filterRows();
    clearTimeout(searchTimer);
    searchTimer=setTimeout(checkVisible,150);
  }
  const openRepo=$('openRepo'),savedRepos=$('savedRepos');
  const picker=repositoryDialog({request,changed:foldersChanged});
  function foldersChanged(origin,result,count){
    catalogRevision++;
    const adding=!!result.added;
    const n=adding?result.added.length:count;
    const summary=(adding?'Saved ':'Forgot ')+n+(n===1?' repository':' repositories');
    if(stopped)return;
    if(active||current!==origin){
      notify(result.skipped?.length?summary+' · '+result.skipped.length+' skipped':summary);
      if(!active)poll();
      return;
    }
    if(adding){
      repos.merge(result.added);
      browse('repos','open');
    }else repos.sync(result.repositories,result.saved);
    presentList();
    filterRows();
    if(result.skipped?.length){
      text($('watchNotice'),summary+'. Unavailable or changed folders skipped. '+result.skipped.join(' · '));
    }else notify(summary);
    poll();
  }

  $('emptyOpen').onclick=()=>openRepo.click();
  openRepo.onclick=()=>chooseFolders(false);
  savedRepos.onclick=()=>chooseFolders(true);
  async function chooseFolders(manage){
    if(stopped||active||openRepo.disabled)return;
    const origin=current;
    openRepo.disabled=savedRepos.disabled=true;
    text($('watchNotice'),'');
    try{
      const result=manage?await request('repositories/saved'):await request('open','POST');
      if(stopped||active||current!==origin||hasModal())return;
      openRepo.disabled=savedRepos.disabled=false;
      (manage?savedRepos:openRepo).focus({preventScroll:true});
      if(result?.error){text($('watchNotice'),result.error);return}
      if(manage||result?.ticket){picker.show(result,origin);return}
      if(!result?.group)return;
      catalogRevision++;
      repos.merge([result]);
      browse(result.group,'open');
      notify('Saved '+result.project);
    }catch(error){
      if(current===origin)text($('watchNotice'),manage?error.message:'Could not open the folder. Choose a local repository or a parent folder.');
    }finally{openRepo.disabled=savedRepos.disabled=false}
  }
  $('searchReviews').oninput=search;
  $('clearSearch').onclick=()=>{
    $('searchReviews').value='';
    search();
    $('searchReviews').focus();
  };
  // Tab still visits each row's actions. Arrows stay on the main results,
  // skipping filtered worktrees and slices inside closed stories.
  function results(){
    if(view==='stories')return stories.results();
    if(view==='repos')return repos.results();
    if(showingCommits())return orderedRows.length?commitResults().map(row=>row.node):[];
    return $('watchList').querySelectorAll('.watchRow:not([hidden])');
  }
  function adjacentCard(items,index,step){
    // Favorites can leave a partial row above the next grid. Stay in the
    // same column when it exists and otherwise use the nearest card.
    const origin=items[index].parentElement;
    let next=index+step;
    while(items[next]?.parentElement.offsetTop===origin.offsetTop)next+=step;
    if(!items[next])return step<0?searchBox:items[index];
    const row=items[next].parentElement.offsetTop;
    for(let i=next;items[i]?.parentElement.offsetTop===row;i+=step){
      if(items[i].parentElement.offsetLeft===origin.offsetLeft)return items[i];
    }
    return items[next];
  }
  function moveResult(e){
    if(e.shiftKey||!e.target.matches('.repoCard,.watchRow,.sliceOpen,.commitRow'))return;
    if(!['Home','End','ArrowUp','ArrowDown','ArrowLeft','ArrowRight'].includes(e.key))return;
    if(view!=='repos'&&['ArrowLeft','ArrowRight'].includes(e.key))return;
    const items=Array.from(results()),index=items.indexOf(e.target);
    if(index<0)return;
    e.preventDefault();
    if(view==='repos'&&['ArrowUp','ArrowDown'].includes(e.key)){
      adjacentCard(items,index,e.key==='ArrowUp'?-1:1).focus();
      return;
    }
    const next={Home:0,End:items.length-1,ArrowLeft:index-1,ArrowRight:index+1,
      ArrowUp:index-1,ArrowDown:Math.min(items.length-1,index+1)};
    const target=next[e.key]<0?searchBox:items[next[e.key]];
    target?.focus();
  }
  document.addEventListener('keydown',async e=>{
    if(stopped||e.defaultPrevented||hasModal()||!menu.hidden)return;
    if(active?.graph&&graph().key(e))return;
    if(active&&sequence.length&&e.shiftKey&&!e.ctrlKey&&!e.altKey&&!e.metaKey&&
        !e.target.matches('input,textarea,select')&&['ArrowUp','ArrowDown'].includes(e.key)){
      e.preventDefault();step(e.key==='ArrowUp'?-1:1);return;
    }
    if(active?.slice&&e.shiftKey&&!e.ctrlKey&&!e.metaKey&&!e.altKey&&
        !e.target.matches('input,textarea,select')&&['ArrowLeft','ArrowRight'].includes(e.key)){
      e.preventDefault();
      $(e.key==='ArrowLeft'?'prevSlice':'nextSlice').click();
      return;
    }
    if(active)Diff.key(e);
    else if(!openRepo.hidden&&e.ctrlKey&&!e.altKey&&!e.shiftKey&&e.key.toLowerCase()==='o'){
      e.preventDefault();openRepo.click();return;
    }
    if(e.defaultPrevented||e.ctrlKey||e.metaKey||e.altKey)return;
    if(!e.target.matches('input,textarea,select')){
      if(e.key==='?'){e.preventDefault();$('aboutBtn').click();return}
      if(e.key.toLowerCase()==='r'){e.preventDefault();$('refresh').click();return}
    }
    if(active){
      if(e.key==='Escape'){e.preventDefault();back()}
      return;
    }
    if(e.key==='Escape'){
      e.preventDefault();
      if(searchBox.value)$('clearSearch').click();
      else if(current.parent||repos.get(view))back();
      return;
    }
    if(e.target!==searchBox){
      if(e.key==='/'){e.preventDefault();searchBox.focus();searchBox.select()}
      else moveResult(e);
      return;
    }
    if(e.key==='Enter'||e.key==='ArrowDown'){
      e.preventDefault();
      if(showingCommits()&&orderedRows.length&&searchBox.value.trim()){
        if(!await commits.ready()||active||stopped||document.activeElement!==searchBox)return;
      }
      const first=results()[0];
      if(e.key==='Enter')first?.click();else first?.focus();
    }
  });
  $('backHome').onclick=back;
  $('refresh').onclick=async()=>{
    const button=$('refresh');
    button.disabled=true;button.classList.add('busy');
    try{
      if(active?.graph){await graph().refresh();return}
      if(view==='stories')await stories.refresh(true);
      if(active){await details(active,true);return}
      if(showingCommits()&&orderedRows.length){
        commits.show(repos.get(view),searchBox.value.trim(),true);
        await Promise.all([commits.ready(),poll(true)]);
      }else await poll(true);
    }
    finally{button.disabled=false;button.classList.remove('busy')}
  };
  $('theme').onclick=()=>{
    const next=document.documentElement.dataset.theme==='dark'?'light':'dark';
    theme(next);Diff.drawRail();savePreference('theme',next);
  };
  $('stopServer').onclick=()=>$('stopDialog').showModal();
  $('confirmStop').onclick=async()=>{
    $('stopDialog').close();
    stopped=true;
    $('stopServer').disabled=hideClean.disabled=$('treeSort').disabled=true;
    try{
      await saving;
      await request('stop','POST');
      state('Stopped');
      $('updateBtn').hidden=true;
      $('refresh').disabled=$('menuButton').disabled=true;
      $('stories').hidden=$('storyBar').hidden=$('watchTable').hidden=$('repoList').hidden=$('browseNav').hidden=$('backRepos').hidden=true;
      $('repoViews').hidden=$('liveHeading').hidden=$('commits').hidden=true;
      document.querySelector('.treeControls').hidden=true;
      $('watchLegend').hidden=$('projectPath').hidden=$('total').hidden=true;
      text($('listTitle'),'Session stopped');
      text($('watchNotice'),'You can close this window. Open PeekCub again to start a new session.');
    }catch{
      stopped=false;
      $('stopServer').disabled=hideClean.disabled=$('treeSort').disabled=false;
      state('Stop unconfirmed','error');
    }
  };
  function tick(){
    if(stopped||document.hidden)return;
    updates.tick();
    const due=!lastList||Date.now()-lastList>=2600;
    if(!active&&view!=='stories'&&(!lastBadge||Date.now()-lastBadge>=1200)){
      lastBadge=Date.now();
      stories.refreshLiveCount();
    }
    if(view==='stories'&&!active?.graph&&!hasModal())stories.pollIndex(due);
    if(active){
      if(active.commit||active.graph&&(active.tip||active.empty||active.stale))return;
      if(active.waiting!==selection&&(!active.slice||!active.tip||!active.version||due))details(active);
      if(active.slice&&due)lastList=Date.now();
    }else{
      if(due)lastList=Date.now();
      const interval=repos.get(view)?projectInterval:view==='stories'?15000:2600;
      if(!lastInventory||Date.now()-lastInventory>=interval){lastInventory=Date.now();poll()}
    }
  }
  let lastList=0,lastInventory=0,lastBadge=0;
  async function start(){
    if(managed){
      try{
        if(token.startsWith('open.')){
          token=(await request('session','POST')).token;
          history.replaceState({peekcub:token,managed}, '', '/');
        }
        await request('window/open','POST');
        addEventListener('pagehide',event=>{
          if(!event.persisted&&!stopped)request('window/close','POST').catch(()=>{});
        });
      }catch{
        state('Session expired','error');
        $('discovering').hidden=true;
        $('watchNotice').textContent='Open PeekCub again to start a local session.';
        return;
      }
    }
    hideClean.disabled=$('treeSort').disabled=true;
    try{
      const settings=await request('preferences');
      hideClean.checked=settings.hideClean;
      startStories.setAttribute('aria-checked',String(settings.startup==='stories'));
      landing=settings.startup==='stories'?'stories':settings.landing;
      if(settings.appUpdate)updates.show(settings.appUpdate);
      folderDialog=!!settings.canOpen;
      openRepo.hidden=$('openKey').hidden=!folderDialog;
      $('treeSort').value=settings.sort;
      theme(settings.theme||'dark');
      Diff.settings(settings,savePreference,readPage,stories.revision);
    }catch{preferenceWarning()}
    if(stopped)return;
    hideClean.disabled=$('treeSort').disabled=false;
    // The story database already identifies its checkouts. Only the add
    // dialog and graph need discovery of unrelated repositories.
    if((resume?.view||landing)==='stories'&&!resume?.graph){
      view='stories';
      await stories.refresh();
      restoreLanding();
      lastList=lastInventory=Date.now();
      poll();
    }
    tick();
    setInterval(tick,650);
    document.addEventListener('visibilitychange',()=>{lastList=lastInventory=lastBadge=0;tick()});
  }
  if(token)start();
  else{
    state('Private session','error');
    $('watchNotice').textContent='Open the private link printed in your PeekCub terminal.';
    $('stopServer').disabled=$('refresh').disabled=true;
    $('discovering').hidden=true;
  }
})();
