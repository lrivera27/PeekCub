'use strict';

// The dashboard, Story picker and Git graph share one repository order.
function repositoryOrder(cards,save){
  const list=$('repoList'),favorites=$('favoriteCards'),regular=$('regularCards');
  const collator=new Intl.Collator(undefined,{numeric:true,sensitivity:'base'});
  const alphabetical=(a,b)=>collator.compare(a.name,b.name)||collator.compare(a.location,b.location);
  const sameIds=(a,b)=>a.length===b.length&&a.every((id,i)=>id===b[i]);
  let confirmed={favorites:[],order:[]},layout=confirmed,pending=0,warning='';
  let sortedCards=[];

  function sortCards(priorities=layout.favorites){
    const rank=new Map(layout.order.map((id,i)=>[id,i+priorities.length]));
    priorities.forEach((id,i)=>rank.set(id,i));
    const last=layout.order.length+priorities.length;
    return [...cards.values()].sort((a,b)=>
      (rank.get(a.id)??last)-(rank.get(b.id)??last)||alphabetical(a,b));
  }

  function sync(value){
    if(!value||pending)return false;
    confirmed=value;
    if(sameIds(layout.favorites,value.favorites)&&sameIds(layout.order,value.order))return false;
    layout=value;
    return true;
  }

  function render(moving=null){
    // A catalog change can invalidate an open menu's move destinations.
    if(menuRepo)closeMenu(true);
    const focus=document.activeElement,stars=new Set(layout.favorites);
    // Moving the first card to the end shouldn't reinsert every other card.
    moving?.entry.remove();
    sortedCards=sortCards();
    let favoriteIndex=0,regularIndex=0;
    for(const repo of sortedCards){
      const starred=stars.has(repo.id);
      if(repo.starred!==starred){
        repo.starred=starred;
        repo.star.setAttribute('aria-pressed',String(starred));
        repo.star.title=starred?'Remove from favorites':'Add to favorites';
      }
      const parent=starred?favorites:regular,index=starred?favoriteIndex++:regularIndex++;
      if(parent.children[index]!==repo.entry)parent.insertBefore(repo.entry,parent.children[index]||null);
    }
    counts();
    // insertBefore can blur a button when its card moves to another section.
    if(focus!==document.activeElement&&list.contains(focus))focus.focus({preventScroll:true});
  }

  function hide(element,hidden){
    if(element.hidden!==hidden)element.hidden=hidden;
  }

  function counts(){
    let favoriteCount=0,regularCount=0;
    for(const repo of sortedCards){
      if(repo.entry.hidden)continue;
      if(repo.starred)favoriteCount++;
      else regularCount++;
    }
    hide($('favoriteSection'),!favoriteCount);
    hide($('regularSection'),!regularCount);
    hide($('regularHeading'),!favoriteCount);
    text($('favoriteCount'),String(favoriteCount));
    text($('regularCount'),String(regularCount));
    for(const repo of sortedCards){
      const movable=(repo.starred?favoriteCount:regularCount)>1;
      hide(repo.grip,!movable);
      if(repo.heading.draggable!==movable)repo.heading.draggable=movable;
    }
    if(menuRepo&&(!menuRepo.grip.isConnected||menuRepo.grip.hidden||menuRepo.entry.hidden))closeMenu();
  }

  async function change(action,next,repo,description){
    pending++;
    layout=next;
    render(repo);
    repo.entry.scrollIntoView({block:'nearest'});
    text($('orderStatus'),description);
    try{
      const result=await save(action);
      if(!result)throw Error();
      confirmed=result;
      if(warning&&$('watchNotice').textContent===warning)text($('watchNotice'),'');
      warning='';
    }catch(error){
      const reason=error.message||'Refresh the repository list and try again.';
      warning='Could not save repository order. '+reason;
      if(!list.hidden)text($('watchNotice'),warning);
      notify(warning);
    }finally{
      pending--;
      if(!pending&&sync(confirmed)){
        render();
        if(repo.entry.contains(document.activeElement))repo.entry.scrollIntoView({block:'nearest'});
      }
    }
  }

  function toggle(repo){
    const favorite=!repo.starred;
    const ids=favorite?[...layout.favorites,repo.id]:layout.favorites.filter(id=>id!==repo.id);
    change({group:repo.id,favorite},{...layout,favorites:ids},repo,
      repo.name+(favorite?' added to favorites':' removed from favorites'));
  }

  function peers(repo){
    return sortedCards.filter(item=>item.starred===repo.starred&&!item.entry.hidden);
  }

  function move(repo,destination){
    // The regular list reserves a slot for each starred card, even if the
    // star came before the first manual move. Only visible peers move.
    const sequence=repo.starred?sortedCards.filter(item=>item.starred):sortCards([]);
    const matches=item=>item.starred===repo.starred&&!item.entry.hidden;
    const shown=sequence.filter(matches);
    const from=shown.indexOf(repo);
    if(from<0)return;
    if(destination==='alphabetical')shown.sort(alphabetical);
    else{
      const to=shown.indexOf(destination);
      if(to<0||from===to)return;
      shown.splice(from,1);
      shown.splice(to,0,repo);
    }

    const previous=sequence.map(item=>item.id);
    let cursor=0;
    const groups=sequence.map(item=>matches(item)?shown[cursor++].id:item.id);
    if(sameIds(groups,previous))return;
    const next=repo.starred?{...layout,favorites:groups}:{...layout,order:groups};
    const status=destination==='alphabetical'?'Sorted A–Z':
      repo.name+' moved to position '+(shown.indexOf(repo)+1)+' of '+shown.length;
    change({favorites:repo.starred,previous,groups},next,repo,status);
  }

  const menu=$('repoMoveMenu'),dashboard=$('dashboard');
  let menuRepo=null,menuScroll=0;
  const items=bindMenu(menu,closeMenu,()=>menuRepo?.grip);
  function closeMenu(restore=false){
    if(!menuRepo)return;
    const grip=menuRepo.grip;
    menuRepo=null;
    menu.hidden=true;
    grip.setAttribute('aria-expanded','false');
    if(restore)grip.focus({preventScroll:true});
  }
  function openMenu(repo){
    const rows=peers(repo),index=rows.indexOf(repo);
    if(index<0||rows.length<2)return;
    const commands={repoFirst:rows[0],repoEarlier:rows[index-1],repoLater:rows[index+1],repoLast:rows.at(-1)};
    for(const [id,destination] of Object.entries(commands)){
      $(id).disabled=!destination||destination===repo;
      $(id).onclick=()=>move(repo,destination);
    }
    const sort=$('repoAlphabetize');
    text(sort.lastElementChild,$('searchReviews').value.trim()?'Sort matches A–Z':
      repo.starred?'Sort favorites A–Z':'Sort repositories A–Z');
    sort.onclick=()=>move(repo,'alphabetical');
    menuRepo=repo;
    menuScroll=dashboard.scrollTop;
    repo.grip.setAttribute('aria-expanded','true');
    menu.hidden=false;
    const box=repo.grip.getBoundingClientRect(),edge=8;
    const y=box.bottom+menu.offsetHeight+edge<=innerHeight?box.bottom+4:box.top-menu.offsetHeight-4;
    menu.style.left=Math.max(edge,box.right-menu.offsetWidth)+'px';
    menu.style.top=Math.max(edge,y)+'px';
    items()[0].focus({preventScroll:true});
  }
  // Scrolling the grip into view can deliver a scroll event after the click.
  dashboard.addEventListener('scroll',()=>{
    if(menuRepo&&dashboard.scrollTop!==menuScroll)closeMenu();
  });
  addEventListener('resize',()=>closeMenu());

  let dragged=null,target=null;
  function clearTarget(){
    if(target)delete target.entry.dataset.drop;
    target=null;
  }
  function endDrag(){
    clearTarget();
    if(dragged)dragged.entry.classList.remove('dragging');
    dragged=null;
  }
  function drag(repo,event){
    if(repo.grip.hidden){event.preventDefault();return}
    closeMenu();
    dragged=repo;
    event.dataTransfer.effectAllowed='move';
    event.dataTransfer.setData('text/plain','');
    const rect=repo.entry.getBoundingClientRect();
    event.dataTransfer.setDragImage(repo.entry,event.clientX-rect.left,event.clientY-rect.top);
    repo.entry.classList.add('dragging');
  }
  function over(repo,event){
    if(!dragged||repo===dragged||repo.starred!==dragged.starred){clearTarget();return}
    event.preventDefault();
    event.dataTransfer.dropEffect='move';
    if(target===repo)return;
    clearTarget();
    target=repo;
    const forward=dragged.entry.compareDocumentPosition(repo.entry)&Node.DOCUMENT_POSITION_FOLLOWING;
    repo.entry.dataset.drop=forward?'after':'before';
  }

  function attach(repo,heading){
    const star=el('button','tool repoFavorite'),grip=el('button','tool repoMove');
    star.type=grip.type='button';
    star.append(icon('star'));
    star.setAttribute('aria-label','Favorite '+repo.name+' · '+repo.location);
    star.onclick=()=>toggle(repo);
    grip.append(icon('grip'));
    grip.title='Drag or click to reorder · Alt+↑ / Alt+↓';
    grip.setAttribute('aria-label','Reorder '+repo.name+' · '+repo.location);
    grip.setAttribute('aria-haspopup','menu');
    grip.setAttribute('aria-expanded','false');
    grip.setAttribute('aria-controls',menu.id);
    grip.onclick=()=>menuRepo===repo?closeMenu(true):openMenu(repo);
    grip.draggable=true;
    repo.node.setAttribute('aria-keyshortcuts','Alt+ArrowUp Alt+ArrowDown');
    repo.entry.onkeydown=e=>{
      if(!e.altKey||e.ctrlKey||e.metaKey||e.shiftKey||!['ArrowUp','ArrowDown'].includes(e.key))return;
      e.preventDefault();
      const rows=peers(repo);
      move(repo,rows[rows.indexOf(repo)+(e.key==='ArrowUp'?-1:1)]);
    };
    repo.entry.append(star,grip);
    Object.assign(repo,{star,grip,heading});
    heading.ondragstart=grip.ondragstart=e=>drag(repo,e);
    repo.entry.ondragover=e=>over(repo,e);
    repo.entry.ondragleave=e=>{
      if(repo===target&&!repo.entry.contains(e.relatedTarget))clearTarget();
    };
    repo.entry.ondrop=e=>{
      if(!dragged||target!==repo)return;
      e.preventDefault();
      const source=dragged;
      endDrag();
      move(source,repo);
    };
    repo.entry.ondragend=endDrag;
  }

  return {attach,ordered:()=>sortedCards,render,counts,sync};
}
