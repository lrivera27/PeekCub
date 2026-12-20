'use strict';
// Each lane holds the next parent expected in that column. Keep the frontier
// across pages so branches and merges meet even at a page boundary.
function graphLines(lanes,commit,working=false){
  const svg=document.createElementNS('http://www.w3.org/2000/svg','svg');
  const colors=['accent','info','purple','gold','plus','minus'];
  const x=i=>10+i*14;
  function shape(tag,lane,attrs){
    const node=document.createElementNS(svg.namespaceURI,tag);
    node.style.color='var(--'+colors[lane%colors.length]+')';
    for(const [key,value] of Object.entries(attrs))node.setAttribute(key,value);
    svg.append(node);
  }
  const paths=new Map();
  function line(from,to,y1,y2){
    const mid=(y1+y2)/2;
    const color=to%colors.length;
    const curve='M'+x(from)+' '+y1+' C'+x(from)+' '+mid+' '+x(to)+' '+mid+' '+x(to)+' '+y2;
    paths.set(color,(paths.get(color)||'')+curve);
  }
  const before=lanes.slice();
  let column=lanes.indexOf(commit.oid);
  if(column<0)column=lanes.length;
  else lanes.splice(column,1);
  let pos=column;
  const parents=working?[commit.oid]:commit.parents;
  for(const parent of parents){
    if(!lanes.includes(parent))lanes.splice(pos++,0,parent);
  }
  const targets=new Map(lanes.map((id,i)=>[id,i]));
  before.forEach((id,i)=>{
    if(id===commit.oid)line(i,i,0,16);
    else line(i,targets.get(id),0,32);
  });
  for(const id of parents)line(column,targets.get(id),16,32);
  for(const [lane,d] of paths)shape('path',lane,{d,stroke:'currentColor','stroke-width':2,fill:'none'});
  if(working)shape('circle',column,{cx:x(column),cy:16,r:4,fill:'var(--panel)',stroke:'currentColor','stroke-width':2});
  else shape('circle',column,{cx:x(column),cy:16,r:4.5,fill:'currentColor',stroke:'var(--panel)','stroke-width':1.5});
  svg.setAttribute('width',x(Math.max(before.length,lanes.length,column+1)));
  svg.setAttribute('height',32);
  svg.setAttribute('aria-hidden','true');
  return svg;
}

// The divider moves in whole rows with the buttons or arrow keys, or freely
// with a pointer. Remember the requested size when a shorter window clamps it.
function graphDivider(scroll){
  const bar=$('graphDivider'),grip=$('resizeGraph'),fold=$('foldGraph');
  const up=$('shrinkGraph'),down=$('growGraph');
  const rowHeight=32;
  let requested=null,drag=null,anchor=null;
  function layout(){
    if(!scroll.getClientRects().length)return;
    const available=Math.floor(innerHeight-scroll.getBoundingClientRect().top-bar.offsetHeight);
    // Leave room for the file and diff toolbars, status and several code lines.
    const readerSpace=innerWidth<=520?240:220;
    const min=available>=readerSpace+2*rowHeight?2*rowHeight:rowHeight;
    const max=Math.max(min,available-readerSpace);
    const initial=Math.min(360,Math.round(innerHeight*.28));
    const height=Math.max(min,Math.min(requested??initial,max));
    if(height!==scroll.offsetHeight){
      // Keep a visible selection in reach without pulling a reader who has
      // scrolled elsewhere back to it. Growing again restores the prior top.
      const row=scroll.querySelector('.graphRow[aria-pressed=true]');
      const top=scroll.scrollTop,bottom=row&&row.offsetTop+row.offsetHeight;
      const visible=row&&row.offsetTop>=top&&bottom<=top+scroll.clientHeight;
      if(!visible)anchor=null;
      else if(anchor?.bottom!==bottom||anchor.applied!==top)anchor={bottom,top};
      scroll.style.height=height+'px';
      if(anchor){
        scroll.scrollTop=Math.max(anchor.top,bottom-height);
        anchor.applied=scroll.scrollTop;
      }
    }
    grip.setAttribute('aria-valuemin',min);
    grip.setAttribute('aria-valuemax',max);
    grip.setAttribute('aria-valuenow',height);
    grip.setAttribute('aria-valuetext',height+' pixels');
    up.disabled=height===min;
    down.disabled=height===max;
  }
  function resize(height){
    requested=height===null?null:Math.round(height);
    layout();
    if(requested!==null)requested=scroll.offsetHeight;
  }
  function collapse(folded){
    scroll.hidden=bar.hidden=folded;
    fold.setAttribute('aria-expanded',String(!folded));
    layout();
  }
  fold.onclick=()=>collapse(!scroll.hidden);
  up.onclick=()=>resize(scroll.offsetHeight-rowHeight);
  down.onclick=()=>resize(scroll.offsetHeight+rowHeight);
  grip.onpointerdown=e=>{
    if(!e.isPrimary||e.button!==0||drag)return;
    grip.setPointerCapture(e.pointerId);
    drag={id:e.pointerId,start:e.clientY,height:scroll.offsetHeight};
    grip.classList.add('dragging');
  };
  grip.onpointermove=e=>{
    if(drag?.id===e.pointerId)resize(drag.height+e.clientY-drag.start);
  };
  grip.onlostpointercapture=()=>{
    drag=null;
    grip.classList.remove('dragging');
  };
  grip.ondblclick=()=>resize(null);
  grip.onkeydown=e=>{
    if(e.altKey||e.metaKey||e.ctrlKey)return;
    const heights={ArrowUp:scroll.offsetHeight-rowHeight,ArrowDown:scroll.offsetHeight+rowHeight,
      Home:Number(grip.getAttribute('aria-valuemin')),End:Number(grip.getAttribute('aria-valuemax')),Enter:null};
    if(!Object.hasOwn(heights,e.key))return;
    e.preventDefault();
    resize(heights[e.key]);
  };
  const observer=new ResizeObserver(layout);
  for(const node of [document.body,$('appBar'),$('preferenceNotice'),scroll.previousElementSibling,bar])observer.observe(node);
  return {collapse};
}

function gitGraph({request,open}){
  const panel=$('graph'),list=$('graphRows'),branch=$('graphBranch'),search=$('graphSearch');
  const baseButton=$('graphBase'),more=$('graphMore'),status=$('graphStatus'),scroll=$('graphScroll');
  const divider=graphDivider(scroll);
  const date=new Intl.DateTimeFormat(undefined,{month:'short',day:'numeric',year:'numeric'});
  // Each comparison owns its file positions, independently of the rows being
  // rebuilt by search, branch changes or a trip back to the worktree list.
  const comparisons=new Map(),unfiltered=new Map(),commits=new Map();
  let baseEntry=null;
  let shownBranch=null,lastOffset=0;
  let lastVisit,origin,repo,tree,entries=[],selected=null,base=null,lanes=[],generation=0,timer,stamp,next,worktrees;
  function highlight(previous){
    if(previous&&previous!==selected){
      previous.node.tabIndex=-1;
      previous.node.setAttribute('aria-pressed','false');
    }
    if(selected){
      selected.node.tabIndex=0;
      selected.node.setAttribute('aria-pressed','true');
    }
    const start=commits.get(base);
    if(start!==baseEntry){
      baseEntry?.node.classList.remove('isBase');
      start?.node.classList.add('isBase');
      baseEntry=start;
    }
    baseButton.setAttribute('aria-pressed',String(!!base));
    baseButton.disabled=!base&&!selected?.commit;
    text(baseButton,base?'From '+base.slice(0,8)+' ×':'Compare from');
    baseButton.title=base?'Clear comparison base':'Use this commit as the starting point, then select another commit';
    baseButton.setAttribute('aria-label',base?'Clear comparison base '+base.slice(0,8):'Compare from this commit');
  }
  function select(entry,focus=true){
    if(!entry)return;
    const previous=selected;
    selected=entry;
    highlight(previous);
    const {commit,live,node}=entry;
    const tip=commit?.oid;
    const from=tip&&base!==tip?base:null;
    if(focus)node.focus({preventScroll:true});
    node.scrollIntoView({block:'nearest'});
    // Setting the starting point alone leaves the comparison intact.
    if(previous===entry&&entry.from===from)return;
    entry.from=from;
    const label=live?'Working tree · '+live.label:(from?from.slice(0,8)+' → ':'')+tip.slice(0,8)+' · '+commit.subject;
    const key=live?'live:'+live.id+':'+(live.binding||live.oid):(from||'parent')+':'+tip;
    const prior=comparisons.get(key);
    const row={graph:true,group:repo.id,project:repo.name,location:live?.location||repo.location,id:live?.id||tree,
      label,tip,scope:prior?.scope,live,base:from,node:origin,savedViews:prior?.savedViews};
    comparisons.set(key,row);
    open(row);
  }
  function add(entry){
    const chart=entry.node.querySelector(':scope > svg');
    if(chart)entry.node.style.minWidth=(Number(chart.getAttribute('width'))+195)+'px';
    entry.node.tabIndex=-1;
    entry.node.setAttribute('aria-pressed','false');
    entry.index=entries.length;
    entry.node.dataset.index=entry.index;
    if(entry.commit)commits.set(entry.commit.oid,entry);
    entries.push(entry);
    entry.node.onclick=()=>select(entry);
    list.append(entry.node);
  }
  function append(commit,offset){
    if(!search.value.trim()){
      for(const live of worktrees.get(commit.oid)||[]){
        const node=el('button','graphRow graphLive');
        node.append(graphLines(lanes,commit,true),icon('branch'),el('span','graphSubject','Working tree · '+live.label),
          el('span','graphPath',live.location));
        node.title='Open uncommitted changes in '+live.location;
        add({live,node,offset});
      }
    }
    const node=el('button','graphRow');
    if(!search.value.trim())node.append(graphLines(lanes,commit));
    const refs=commit.refs.join(' · ');
    if(refs)node.append(el('span','graphRef',refs));
    const when=new Date(commit.date*1000);
    node.append(el('span','graphSubject',commit.subject||'(no subject)'),el('span','graphAuthor',commit.author),
      el('span','graphDate',Number.isFinite(+when)?date.format(when):''),el('code','',commit.oid.slice(0,8)));
    node.title=[commit.subject,refs,commit.author,when.toLocaleString(),commit.oid].filter(Boolean).join('\n');
    add({commit,node,offset});
  }
  function bookmark(){
    const previous=selected&&{offset:selected.offset,commit:selected.commit,live:selected.live};
    return {previous,stamp,lastOffset,top:scroll.scrollTop,left:scroll.scrollLeft};
  }
  async function load(older=false,refresh=false,restore=null){
    const visit=++generation;
    const paging=older&&document.activeElement===more;
    const firstNew=entries.length;
    clearTimeout(timer);
    more.hidden=true;
    text(status,'Loading…');
    if(!older){
      if(selected&&shownBranch!==null)unfiltered.set(shownBranch,bookmark());
      shownBranch=search.value.trim()?null:branch.value;
      restore??=refresh?bookmark():unfiltered.get(shownBranch);
      selected=null;entries=[];lanes=[];next=0;stamp=null;lastOffset=0;
      commits.clear();
      list.replaceChildren();scroll.scrollTop=scroll.scrollLeft=0;
      highlight();
    }
    const previous=restore?.previous;
    try{
      if(!older&&(refresh||!worktrees)){
        const all=await request('worktrees','GET','',refresh);
        if(visit!==generation)return;
        const members=all.filter(item=>item.group===repo.id);
        tree=(members.find(item=>item.primary)||members[0])?.id;
        if(!tree)throw Error('Repository unavailable');
        worktrees=new Map();
        for(const live of members){
          if(!worktrees.has(live.oid))worktrees.set(live.oid,[]);
          worktrees.get(live.oid).push(live);
        }
      }
      let keep=null,offset;
      do{
        offset=next;
        const current=branch.value;
        const data=await request('graph','POST','',false,{tree,offset,stamp,query:search.value,branch:current||null});
        if(visit!==generation)return;
        stamp=data.stamp;next=data.next;lastOffset=offset;
        if(!offset){
          branch.replaceChildren(new Option('All branches',''));
          for(const b of data.branches)branch.add(new Option(b.name,b.ref,false,b.ref===current));
        }
        for(const commit of data.commits)append(commit,offset);
        if(previous)keep=previous.live?entries.find(e=>e.live?.id===previous.live.id):commits.get(previous.commit.oid);
        // A new commit can push the selected row onto the following page.
        // Stop there even if a sparse search lost its only matching commit.
      }while(restore&&next!==null&&((previous&&!keep&&offset<=previous.offset)||
        (stamp===restore.stamp&&next<=restore.lastOffset)));
      more.hidden=next===null;
      text(more,search.value.trim()?'Search older commits':'Load older commits');
      text(status,entries.length?'':next!==null?'No matches yet':'No commits found');
      if(!selected&&entries.length)select(keep||entries.find(e=>e.commit),
        !search.matches(':focus')&&!branch.matches(':focus')&&!scroll.hidden);
      else highlight();
      if(keep&&stamp===restore.stamp){
        scroll.scrollTop=restore.top;
        scroll.scrollLeft=restore.left;
      }
      if(!entries.length)openEmpty(status.textContent);
      if(paging&&document.activeElement===document.body){
        const target=entries[firstNew]?.node||(!more.hidden?more:selected?.node||search);
        target.focus();
      }
    }catch(error){
      if(visit!==generation)return;
      text(status,error.message);
      if(!older)openEmpty(error.message);
      else if(paging&&document.activeElement===document.body)(selected?.node||search).focus();
    }
  }
  function openEmpty(label,push=true){
    open({graph:true,group:repo.id,empty:true,id:tree,project:repo.name,location:repo.location,label,node:origin},push);
  }
  function choose(repos,view){
    const current=repos.get(view);
    if(current)return start(current);
    const projects=repos.all();
    if(projects.length===1)return start(projects[0]);
    const picker=$('graphPicker'),filter=$('graphFilter'),options=$('graphProjects');
    function show(){
      const terms=filter.value.toLowerCase().trim().split(/\s+/);
      options.replaceChildren();
      for(const project of projects){
        if(!terms.every(word=>project.search.includes(word))||!repos.get(project.id))continue;
        const button=el('button','graphRepo'),labels=el('span','graphRepoText');
        labels.append(el('strong','',project.name),el('small','',project.location));
        button.append(icon('repo'),labels,icon('right'));
        button.title=project.location;
        button.onclick=()=>{
          picker.close();
          const chosen=repos.get(project.id);
          if(chosen)start(chosen);
          else text($('watchNotice'),'Repository no longer available.');
        };
        options.append(button);
      }
      $('graphNoMatch').hidden=!!options.childElementCount;
    }
    filter.value='';
    filter.oninput=show;
    filter.onkeydown=e=>{
      if(e.key==='Enter'){e.preventDefault();options.firstElementChild?.click()}
      if(e.key==='ArrowDown'){e.preventDefault();options.firstElementChild?.focus()}
      if(e.key==='ArrowUp'){e.preventDefault();options.lastElementChild?.focus()}
    };
    options.onkeydown=e=>{
      if(e.altKey||e.metaKey||e.ctrlKey)return;
      const targets={ArrowDown:e.target.nextElementSibling||filter,ArrowUp:e.target.previousElementSibling||filter,
        Home:options.firstElementChild,End:options.lastElementChild};
      if(!Object.hasOwn(targets,e.key))return;
      e.preventDefault();
      targets[e.key]?.focus();
    };
    show();
    picker.showModal();
  }
  function start(project,push=true,button=$('openGraph')){
    const restore=!push&&lastVisit?.group===project.id?lastVisit:null;
    origin=restore?.origin?.isConnected?restore.origin:button;
    repo=project;tree=repo.members[0].id;
    if(!restore){
      comparisons.clear();
      unfiltered.clear();
    }
    shownBranch=null;
    panel.hidden=false;
    base=restore?.base||null;
    search.value=restore?.query||'';
    branch.replaceChildren(new Option('All branches',''));
    if(restore?.ref)branch.add(new Option(restore.name,restore.ref,false,true));
    openEmpty('Loading history…',push);
    divider.collapse(restore?.folded??false);
    load(false,false,restore);
  }
  function close(){
    generation++;clearTimeout(timer);
    // Keep the last forward destination in memory. No commit or query in browser history.
    lastVisit={...bookmark(),group:repo.id,origin,base,folded:scroll.hidden,query:search.value,
      ref:branch.value,name:branch.selectedOptions[0]?.text};
    panel.hidden=true;list.replaceChildren();entries=[];selected=null;worktrees=null;
    commits.clear();baseEntry=null;
  }
  branch.onchange=()=>load();
  search.oninput=()=>{
    generation++;clearTimeout(timer);
    more.hidden=true;
    timer=setTimeout(()=>load(),240);
  };
  more.onclick=()=>load(true);
  baseButton.onclick=()=>{
    base=base?null:selected.commit.oid;
    if(selected)select(selected);
    else highlight();
  };
  function key(e){
    if(e.target===search&&e.key==='Escape'&&search.value){
      e.preventDefault();
      search.value='';
      load();
      return true;
    }
    if(scroll.hidden||e.target.matches('input,select,textarea')||e.altKey||e.metaKey||e.ctrlKey)return false;
    if(!['ArrowUp','ArrowDown'].includes(e.key)||!list.contains(e.target)&&!e.shiftKey)return false;
    e.preventDefault();
    const current=list.contains(e.target)?entries[Number(e.target.dataset.index)]:selected;
    if(current)select(entries[current.index+(e.key==='ArrowUp'?-1:1)]);
    return true;
  }
  return {start,choose,close,key,refresh:()=>load(false,true)};
}
