'use strict';
const $=id=>document.getElementById(id);
function el(tag,cls='',text=null){
  const node=document.createElement(tag);
  if(cls)node.className=cls;
  if(text!=null)node.textContent=text;
  return node;
}
function text(node,value){
  if(node.textContent!==value)node.textContent=value;
}
const glyphs={
  menu:'M3 6h18M3 12h18M3 18h18',
  jump:'M5 4v9a3 3 0 0 0 3 3h13m-5-5 5 5-5 5',
  graph:'M6 2v4m0 4v5m0 4v3M6 6a2 2 0 1 0 0 4 2 2 0 1 0 0-4M6 15a2 2 0 1 0 0 4 2 2 0 1 0 0-4M8 17c8 0 10-2 10-7m0-4V2m0 4a2 2 0 1 0 0 4 2 2 0 1 0 0-4',
  layers:'m12 3 10 5-10 5L2 8zm-10 9 10 5 10-5M2 16l10 5 10-5',
  plus:'M12 5v14M5 12h14',
  bookmark:'M5 20V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2v15l-7-4z',
  star:'m12 2.4 3 6.2 6.8 1-4.9 4.8 1.2 6.8-6.1-3.3-6.1 3.3 1.2-6.8-4.9-4.8 6.8-1z',
  grip:'M9 5h.1M15 5h.1M9 12h.1M15 12h.1M9 19h.1M15 19h.1',
  first:'M5 4h14m-7 16V8m-5 5 5-5 5 5',
  last:'M5 20h14M12 4v12m-5-5 5 5 5-5',
  addStory:'M5 20V5a2 2 0 0 1 2-2h10a2 2 0 0 1 2 2v15l-7-4zM9 9h6m-3-3v6',
  back:'M19 12H4m7-7-7 7 7 7',
  left:'m15 5-7 7 7 7', right:'m9 5 7 7-7 7', up:'m5 15 7-7 7 7', down:'m5 9 7 7 7-7',
  search:'M17 10.5a6.5 6.5 0 1 1-13 0 6.5 6.5 0 0 1 13 0Zm-2 5 5 5',
  folder:'M3 7V4h7l2 3h9v13H3zM3 10h18',
  folderOpen:'M3 18V4h7l2 3h8v3M3 20l3-9h16l-3 9z',
  changes:'M5 3h14v18H5zM9 9h6m-3-3v6M9 16h6',
  collapse:'M4 3h13v3M3 4v13h3M8 8h13v13H8zM11 14.5h7',
  expand:'M4 3h13v3M3 4v13h3M8 8h13v13H8zM11 14.5h7M14.5 11v7',
  repo:'M5 19V5a2 2 0 0 1 2-2h12v14H7a2 2 0 0 0 0 4h2m6 0h4v-4M9 7h6m-6 4h3m0 6v5',
  branch:'M6 3v13m0 0a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5Zm12-8a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5ZM6 16c0-7 12 0 12-8',
  sort:'M4 4v16l-3-3m3 3 3-3M10 5h11M10 11h8M10 17h5',
  tree:'M4 4h6v5H4zM7 9v10h7M7 12h7m0-2h6v4h-6zm0 7h6v4h-6z',
  wrap:'M3 5h18M3 10h15a4 4 0 0 1 0 8h-6m4-4-4 4 4 4M3 16h5',
  sidebar:'M3 4h18v16H3zM9 4v16', split:'M3 4h18v16H3zM12 4v16M6 9h3m6 5h3',
  inline:'M3 4h18v16H3zM3 12h18M7 8h5m0 8h5',
  copy:'M9 8h11v13H9zM5 16H3V3h11v2',
  update:'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0Zm-9 5V7m-4 4 4-4 4 4',
  external:'M14 4h6v6m0-6-9 9M9 5H4v15h15v-5',
  refresh:'M20 10a8 8 0 0 0-14-3L3 10m0 0V4m0 6h6m-5 4a8 8 0 0 0 14 3l3-3m0 0v6m0-6h-6',
  keys:'M2 5h20v14H2zM6 9h.1M10 9h.1M14 9h.1M18 9h.1M6 12h.1M10 12h.1M14 12h.1M18 12h.1M8 15h8',
  sun:'M17 12a5 5 0 1 1-10 0 5 5 0 0 1 10 0ZM12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5M19 19l-1.5-1.5M5 19l1.5-1.5M19 5l-1.5 1.5',
  moon:'M21 14A9 9 0 0 1 10 3a9.1 9.1 0 1 0 11 11Z',
  power:'M12 2v9M7 5a9 9 0 1 0 10 0',
  close:'M6 6l12 12m0-12L6 18',
  check:'m4 12 5 5L20 6',
  checkCircle:'M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0Zm-15 0 3 3 7-7',
  file:'M6 3h8l5 5v13H6zM14 3v6h5M9 13h6M9 17h4',
  edit:'m5 16 12-12 4 4L9 20l-5 1zM14 7l4 4',
  trash:'M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7m4-7v7',
  dot:'M9 12h6M12 9v6', minus:'M8 12h8',
  commit:'M8 12a4 4 0 1 0 8 0 4 4 0 0 0-8 0zM2 12h6m8 0h6',
  arrow:'M4 12h16m-5-5 5 5-5 5',
  alert:'M12 3 2 21h20zM12 10v4m0 3v.2'
};
function setIcon(node,name){
  if(node.firstChild&&node.dataset.icon===name)return;
  node.dataset.icon=name;
  node.setAttribute('aria-hidden','true');
  const ns='http://www.w3.org/2000/svg';
  const svg=document.createElementNS(ns,'svg'),path=document.createElementNS(ns,'path');
  svg.setAttribute('viewBox','0 0 24 24');
  path.setAttribute('d',glyphs[name]);
  svg.append(path);
  node.replaceChildren(svg);
}
function icon(name){
  const node=el('i');
  setIcon(node,name);
  return node;
}
for(const node of document.querySelectorAll('i[data-icon]'))setIcon(node,node.dataset.icon);
function stats(target,added,removed){
  const key=added+':'+removed;
  if(target.dataset.stat===key)return;
  target.dataset.stat=key;
  target.replaceChildren(el('span','added','+'+added),el('span','removed','−'+removed));
}
function changeBar(added,removed){
  const bar=el('span','barStats');
  bar.setAttribute('aria-hidden','true');
  const total=added+removed;
  if(!total)return bar;
  const count=Math.min(14,Math.max(2,Math.ceil(2.1*Math.log2(total+1))));
  const plus=Math.min(removed?count-1:count,Math.max(added?1:0,Math.round(count*added/total)));
  for(let i=0;i<14;i++){
    const section=el('span');
    if(i<count)section.dataset.kind=i<plus?'add':'del';
    bar.append(section);
  }
  return bar;
}
function theme(mode){
  document.documentElement.dataset.theme=mode;
  const light=mode==='light';
  setIcon($('theme').firstElementChild,light?'moon':'sun');
  text($('theme').lastElementChild,light?'Use dark theme':'Use light theme');
}
let toastTimer;
function notify(message){
  clearTimeout(toastTimer);
  text($('toast'),message);
  $('toast').hidden=false;
  toastTimer=setTimeout(()=>$('toast').hidden=true,2300);
}
function setMode(mode){
  document.body.dataset.mode=mode;
  $('diff').hidden=mode!=='diff';
  $('waitingPanel').hidden=mode!=='waiting';
}
function waiting(title,info,kind='refresh'){
  text($('waitingPanel').querySelector('h1'),title);
  setIcon($('waitingPanel').querySelector('i'),kind);
  text($('waitingStatus'),info);
  setMode('waiting');
}

// Menu commands use the same controls as the toolbar and keyboard shortcuts.
// Restore focus before dispatch so dialogs return to a visible button.
function applicationMenu(){
  const trigger=$('menuButton'),menu=$('appMenu');
  const commands={menuOpen:'openRepo',menuFind:'findBtn',menuJump:'fileRange',
    menuCopy:'copyPath',menuUpdate:'updateBtn'};
  for(const [id,target] of Object.entries(commands))$(id).onclick=()=>$(target).click();
  const items=bindMenu(menu,close,()=>trigger.parentElement);
  function open(last=false){
    const home=document.body.dataset.mode==='home';
    const reading=!$('diff').hidden&&!$('fileBar').hidden;
    $('menuOpen').hidden=!home||$('openRepo').hidden||$('openRepo').disabled;
    $('openGraph').hidden=!home||$('openGraph').disabled;
    $('startStories').hidden=!home;
    $('menuCopy').hidden=!reading;
    $('menuFind').hidden=!reading||$('findBtn').disabled;
    $('menuJump').hidden=!reading||$('fileRange').disabled;
    $('menuDivider').hidden=!home&&!reading;
    $('stopDivider').hidden=$('stopServer').hidden=!home||$('stopServer').disabled;
    menu.hidden=false;
    trigger.setAttribute('aria-expanded','true');
    items().at(last?-1:0)?.focus();
  }
  function close(restore=false){
    if(menu.hidden)return;
    menu.hidden=true;
    trigger.setAttribute('aria-expanded','false');
    if(restore)trigger.focus({preventScroll:true});
  }
  trigger.onclick=()=>menu.hidden?open():close(true);
  trigger.onkeydown=e=>{
    if(!['ArrowUp','ArrowDown'].includes(e.key))return;
    e.preventDefault();
    open(e.key==='ArrowUp');
  };
  return menu;
}
function bindMenu(menu,close,anchor=()=>null){
  const items=()=>Array.from(menu.querySelectorAll('button:not([hidden]):not(:disabled)'));
  menu.onkeydown=e=>{
    e.stopPropagation();
    if(e.key==='Escape'||e.key==='Tab'){
      if(e.key==='Escape')e.preventDefault();
      close(true);
      return;
    }
    if(e.altKey||e.metaKey||e.ctrlKey)return;
    const choices=items(),index=choices.indexOf(e.target);
    const next={ArrowDown:(index+1)%choices.length,ArrowUp:(index+choices.length-1)%choices.length,
      Home:0,End:choices.length-1};
    if(Object.hasOwn(next,e.key)){
      e.preventDefault();
      choices[next[e.key]].focus();
    }else if(e.key==='?'){
      e.preventDefault();
      $('aboutBtn').click();
    }else if(e.key.length===1&&e.key.trim()){
      const ordered=choices.slice(index+1).concat(choices.slice(0,index+1));
      ordered.find(item=>item.textContent.trim().toLowerCase().startsWith(e.key.toLowerCase()))?.focus();
    }
  };
  // Return focus before a command opens a dialog or leaves the list.
  menu.addEventListener('click',e=>{
    if(e.target.closest('button'))close(true);
  },{capture:true});
  function outside(e){
    if(!menu.hidden&&!menu.contains(e.target)&&!anchor()?.contains(e.target))close();
  }
  document.addEventListener('pointerdown',outside);
  document.addEventListener('focusin',outside);
  addEventListener('popstate',()=>close());
  return items;
}
$('aboutBtn').onclick=()=>$('about').showModal();
for(const button of document.querySelectorAll('[data-close]'))button.onclick=()=>button.closest('dialog').close();
for(const dialog of document.querySelectorAll('dialog'))dialog.addEventListener('click',e=>{
  if(e.target!==dialog)return;
  const r=dialog.getBoundingClientRect();
  if(e.clientX<r.left||e.clientX>r.right||e.clientY<r.top||e.clientY>r.bottom)dialog.close();
});
