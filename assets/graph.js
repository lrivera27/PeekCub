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

function gitGraph({request,open}){
  const panel=$('graph'),list=$('graphRows'),branch=$('graphBranch'),search=$('graphSearch');
  const baseButton=$('graphBase'),more=$('graphMore'),status=$('graphStatus'),scroll=$('graphScroll');
  const date=new Intl.DateTimeFormat(undefined,{month:'short',day:'numeric',year:'numeric'});
  let lastVisit,origin,repo,tree,entries=[],selected=null,base=null,lanes=[],generation=0,timer,stamp,next,worktrees;
  function highlight(){
    for(const entry of entries){
      entry.node.tabIndex=entry===selected?0:-1;
      entry.node.setAttribute('aria-pressed',String(entry===selected));
      entry.node.classList.toggle('isBase',entry.commit?.oid===base);
    }
    baseButton.setAttribute('aria-pressed',String(!!base));
    baseButton.disabled=!base&&!selected?.commit;
    text(baseButton,base?'From '+base.slice(0,8)+' ×':'Compare from');
    baseButton.title=base?'Clear comparison base':'Use this commit as the starting point, then select another commit';
  }
  function select(entry,focus=true,scope="saved"){
    if(!entry)return;
    selected=entry;
    highlight();
    const {commit,live,node}=entry;
    const tip=commit?.oid;
    const from=tip&&base!==tip?base:null;
    const label=live?'Working tree · '+live.label:(from?from.slice(0,8)+' → ':'')+tip.slice(0,8)+' · '+commit.subject;
    open({graph:true,group:repo.id,project:repo.name,location:live?.location||repo.location,id:live?.id||tree,
      label,tip,scope,live,base:from,node:origin});
    if(focus)node.focus({preventScroll:true});
    node.scrollIntoView({block:'nearest'});
  }
  function add(entry){
    const chart=entry.node.querySelector(':scope > svg');
    if(chart)entry.node.style.minWidth=(Number(chart.getAttribute('width'))+195)+'px';
    entry.node.tabIndex=-1;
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
  async function load(older=false,refresh=false,restore=null){
    const visit=++generation;
    const paging=older&&document.activeElement===more;
    const firstNew=entries.length;
    clearTimeout(timer);
    more.hidden=true;
    text(status,'Loading…');
    const previous=restore?.previous||(refresh?selected:null);
    const scope=restore?.scope||(previous?.live?$('compare').value:'saved');
    if(!older){
      selected=null;entries=[];lanes=[];next=0;stamp=null;
      list.replaceChildren();scroll.scrollTop=0;
      highlight();
    }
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
        stamp=data.stamp;next=data.next;
        if(!offset){
          branch.replaceChildren(new Option('All branches',''));
          for(const b of data.branches)branch.add(new Option(b.name,b.ref,false,b.ref===current));
        }
        for(const commit of data.commits)append(commit,offset);
        if(previous)keep=entries.find(e=>e.live?e.live.id===previous.live?.id:e.commit.oid===previous.commit?.oid);
        // A new commit can push the selected row onto the following page.
        // Stop there even if a sparse search lost its only matching commit.
      }while(previous&&!keep&&next!==null&&offset<=previous.offset);
      more.hidden=next===null;
      text(more,search.value.trim()?'Search older commits':'Load older commits');
      text(status,entries.length?'':next!==null?'No matches yet':'No commits found');
      if(!selected&&entries.length)select(keep||entries.find(e=>e.commit),
        !search.matches(':focus')&&!branch.matches(':focus')&&!scroll.hidden,keep?scope:'saved');
      else highlight();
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
      const query=filter.value.toLowerCase().trim();
      options.replaceChildren();
      for(const project of projects){
        if(!project.search.includes(query)||!repos.get(project.id))continue;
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
    };
    show();
    picker.showModal();
  }
  function start(project,push=true,button=$('openGraph')){
    const restore=!push&&lastVisit?.group===project.id?lastVisit:null;
    origin=restore?.origin?.isConnected?restore.origin:button;
    repo=project;tree=repo.members[0].id;
    panel.hidden=scroll.hidden=false;
    $('foldGraph').setAttribute('aria-expanded','true');
    base=restore?.base||null;
    search.value=restore?.query||'';
    branch.replaceChildren(new Option('All branches',''));
    if(restore?.ref)branch.add(new Option(restore.name,restore.ref,false,true));
    openEmpty('Loading history…',push);
    load(false,false,restore);
  }
  function close(){
    generation++;clearTimeout(timer);
    // Keep the last forward destination in memory. No commit or query in browser history.
    const previous=selected&&{offset:selected.offset,commit:selected.commit,live:selected.live};
    lastVisit={group:repo.id,origin,previous,base,query:search.value,scope:$('compare').value,
      ref:branch.value,name:branch.selectedOptions[0]?.text};
    panel.hidden=true;list.replaceChildren();entries=[];selected=null;worktrees=null;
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
  $('foldGraph').onclick=()=>{
    scroll.hidden=!scroll.hidden;
    $('foldGraph').setAttribute('aria-expanded',String(!scroll.hidden));
    Diff.drawRail();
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
    const current=entries.find(entry=>entry.node===e.target)||selected;
    select(entries[entries.indexOf(current)+(e.key==='ArrowUp'?-1:1)]);
    return true;
  }
  return {start,choose,close,key,refresh:()=>load(false,true)};
}
