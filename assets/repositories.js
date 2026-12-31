'use strict';
// The catalog contains only repository identities. A visit fills in that
// project's worktrees and keeps the controls available for Back and Forward.
function repositoryIndex(open,saveOrder,prepare){
  const cards=new Map(),offline=new Set(),list=$('repoList');
  let saved=new Set();
  const layout=repositoryOrder(cards,saveOrder);

  function card({group:id,project:name,location}){
    const entry=el('div','repoEntry'),node=el('button','repoCard'),heading=el('span','repoHeading');
    const glyph=el('span','repoGlyph'),labels=el('span','repoLabels');
    const worktrees=el('span','repoWorktrees'),commits=el('button','repoCommits');
    glyph.append(icon('repo'));
    const title=el('span','repoTitle'),bookmark=icon('bookmark');
    bookmark.title='Saved repository';
    title.append(el('span','repoName',name),bookmark);
    labels.append(title,el('span','repoLocation',location));
    heading.append(glyph,labels);
    worktrees.append(icon('branch'),'Worktrees');
    commits.append(icon('commit'),'Commits');
    node.type=commits.type='button';
    node.append(heading,worktrees);
    node.title=commits.title=location;
    node.setAttribute('aria-label','Worktrees · '+name+' · '+location);
    commits.setAttribute('aria-label','Commits · '+name+' · '+location);
    node.onclick=()=>open(id,'trees',node);
    commits.onclick=()=>open(id,'commits',commits);
    entry.append(node,commits);
    const repo={id,entry,node,bookmark,commits,worktrees,name,location,search:(name+' '+location).toLowerCase(),members:[],loaded:false};
    // Ignore the pointer passing through a card on its way down the list.
    // A press or keyboard focus is already an explicit target.
    let hover;
    node.onpointerenter=()=>{hover=setTimeout(()=>prepare(repo),60)};
    node.onpointerleave=()=>clearTimeout(hover);
    node.onpointerdown=node.onfocus=()=>prepare(repo);
    layout.attach(repo,heading);
    return repo;
  }

  function include(item,remember){
    const repo=cards.get(item.group)||card(item);
    if(remember)saved.add(item.group);
    const unavailable=!!item.unavailable;
    if(repo.node.disabled!==unavailable){
      if(unavailable)offline.add(repo.id);
      else offline.delete(repo.id);
      repo.node.disabled=repo.commits.disabled=unavailable;
      repo.worktrees.replaceChildren(icon('branch'),unavailable?'Unavailable':'Worktrees');
      repo.node.setAttribute('aria-label',(unavailable?'Unavailable':'Worktrees')+' · '+repo.name+' · '+repo.location);
      repo.node.title=unavailable?'This saved folder is unavailable. PeekCub will check again.':repo.location;
      repo.members=[];
      repo.loaded=false;
    }
    const hidden=!saved.has(item.group);
    if(repo.bookmark.hidden!==hidden)repo.bookmark.hidden=hidden;
    cards.set(repo.id,repo);
    return repo;
  }

  function sync(items,remembered,order){
    let changed=layout.sync(order);
    saved=new Set(remembered);
    const present=new Set(items.map(item=>item.group));
    for(const [id,repo] of cards)if(!present.has(id)){
      cards.delete(id);
      offline.delete(id);
      repo.entry.remove();
      changed=true;
    }
    merge(items,false,changed);
  }

  function merge(items,remember=true,changed=false){
    const size=cards.size;
    items.forEach(item=>include(item,remember));
    if(changed||size!==cards.size)layout.render();
  }

  // The compact list only needs the shortest unique folder suffix. Keep
  // the full path for Worktrees, the accessible label and the tooltip.
  function locationHints(members){
    const counts=new Map();
    const paths=members.map(row=>{
      const parts=row.location.split(/(?<=[\\/])/);
      const suffixes=[];
      for(const part of parts.reverse()){
        const path=part+(suffixes.at(-1)||'');
        suffixes.push(path);
        counts.set(path,(counts.get(path)||0)+1);
      }
      return suffixes;
    });
    members.forEach((row,i)=>{
      const name=paths[i].find(path=>counts.get(path)===1)||row.location;
      const prefix=row.location.slice(0,row.location.length-name.length);
      row.hint.replaceChildren(el('span','pathPrefix',prefix),name);
    });
  }

  function inventory(members){
    locationHints(members);
    return {members,loaded:true,signature:signature(members)};
  }

  function signature(members){
    // An unresolved checkout and a confirmed unborn branch are distinct.
    return members.map(row=>row.id+':'+(row.pendingTip&&!row.oid?'?':row.oid)+':'+row.binding).join('|');
  }

  function filter(terms){
    let shown=0;
    for(const repo of cards.values()){
      const hidden=!terms.every(word=>repo.search.includes(word));
      if(repo.entry.hidden!==hidden)repo.entry.hidden=hidden;
      if(!hidden)shown++;
    }
    layout.counts();
    return shown;
  }

  const all=()=>layout.ordered().filter(repo=>!repo.node.disabled);
  return {sync,merge,inventory,signature,filter,all,
    get hasSaved(){return !!saved.size},
    get:id=>offline.has(id)?undefined:cards.get(id),
    get size(){return cards.size-offline.size},get count(){return cards.size},
    results:()=>list.querySelectorAll('.repoEntry:not([hidden]) .repoCard:enabled')};
}


// The native chooser owns the folder paths. Submit only IDs from this preview.
function repositoryDialog({request,changed}){
  const dialog=$('repositoryDialog'),list=$('repositoryChoices'),search=$('filterRepositories');
  const toggle=$('selectRepositories'),apply=$('applyRepositories'),cancel=$('cancelRepositories');
  const message=$('repositoryError'),empty=$('repositoryEmpty'),source=$('repositorySource');
  const collator=new Intl.Collator(undefined,{numeric:true,sensitivity:'base'});
  let current=null;

  function choice(item,saved){
    const label=el('label','repositoryChoice'),box=el('input'),detail=el('span','repositoryInfo');
    box.type='checkbox';
    box.checked=current.adding;
    box.disabled=saved;
    detail.append(el('strong','repositoryChoiceName',item.project),el('span','repoLocation',item.location));
    label.title=item.location;
    label.append(box,detail);
    if(saved)label.append(el('span','alreadySaved','Saved'));
    list.append(label);
    return {label,box,saved,group:item.group,query:(item.project+' '+item.location).toLowerCase()};
  }

  function update(){
    const {choices,adding,busy}=current;
    const enabled=choices.filter(item=>!item.saved);
    const matches=enabled.filter(item=>!item.label.hidden);
    const selected=enabled.filter(item=>item.box.checked).length;
    const visible=matches.filter(item=>item.box.checked).length;
    toggle.disabled=busy||!matches.length;
    toggle.checked=!!visible&&visible===matches.length;
    toggle.indeterminate=!!visible&&visible<matches.length;
    text(toggle.nextElementSibling,search.value.trim()?'Select matches':'Select all');
    text($('selectedRepositories'),enabled.length?selected+' of '+enabled.length+' selected':'All saved');
    apply.disabled=busy||!selected;
    const verb=adding?'Add':'Forget';
    text(apply,busy?(adding?'Adding…':'Forgetting…'):selected?verb+' '+selected+(selected===1?' repository':' repositories'):verb+' selected');
  }

  function filter(){
    const terms=search.value.toLowerCase().trim().split(/\s+/);
    for(const item of current.choices)item.label.hidden=!terms.every(word=>item.query.includes(word));
    const any=current.choices.some(item=>!item.label.hidden);
    list.hidden=!any;
    empty.hidden=any;
    text(empty,current.choices.length?'No matching repositories.':'No saved repositories yet.');
    update();
  }

  function show(data,origin){
    const adding=!!data.ticket,items=adding?data.repositories:data;
    const saved=new Set(data.saved);
    current={adding,origin,ticket:data.ticket,busy:false,choices:[]};
    dialog.dataset.mode=adding?'add':'forget';
    text($('repositoryTitle'),adding?'Add repositories':'Saved repositories');
    text($('repositoryHelp'),adding?'Choose which repositories to keep in PeekCub. Linked worktrees stay together.':
      'Forget saved folders without deleting files or Stories. Automatically discovered projects still appear.');
    source.hidden=!adding;
    text(source.lastElementChild,data.folder||'');
    source.title=data.folder||'';
    message.hidden=!data.truncated;
    text(message,data.truncated?'Only part of this folder was searched. Choose a more specific folder to see the rest.':'');
    list.replaceChildren();
    search.value='';
    search.disabled=false;
    text(cancel,'Cancel');
    const ordered=[...items].sort((a,b)=>collator.compare(a.project,b.project)||collator.compare(a.location,b.location));
    current.choices=ordered.map(item=>choice(item,saved.has(item.group)));
    $('repositorySelection').hidden=$('repositorySearch').hidden=apply.hidden=!items.length;
    filter();
    dialog.showModal();
    list.scrollTop=0;
    (items.length?search:cancel).focus();
  }
  search.oninput=filter;
  toggle.onchange=()=>{
    for(const item of current.choices)if(!item.saved&&!item.label.hidden)item.box.checked=toggle.checked;
    update();
  };
  list.onchange=update;
  dialog.onclose=()=>{
    if(dialog.open)return;
    current=null;
    list.replaceChildren();
  };
  function working(value){
    current.busy=value;
    search.disabled=value;
    for(const item of current.choices)item.box.disabled=value||item.saved;
    text(cancel,value?'Hide':'Cancel');
    update();
  }
  apply.onclick=async()=>{
    const session=current;
    if(!session||session.busy)return;
    const groups=session.choices.filter(item=>!item.saved&&item.box.checked).map(item=>item.group);
    if(!groups.length)return;
    const data=session.adding?{ticket:session.ticket,groups}:{groups};
    message.hidden=true;
    working(true);
    try{
      const result=await request('repositories/'+(session.adding?'add':'forget'),'POST','',false,data);
      if(!result)throw Error('The selection is no longer available. Choose the folder again.');
      if(current===session)dialog.close();
      changed(session.origin,result,groups.length);
    }catch(error){
      if(current!==session||!dialog.open){notify(error.message);return}
      working(false);
      text(message,error.message);
      message.hidden=false;
    }
  };
  return {show};
}
