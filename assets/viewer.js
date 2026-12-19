'use strict';
let model = null, fullReview = null, routes = [], hiddenViewed = new Map();
const sources = new Map();
// Match common test paths and file conventions, not arbitrary "test" substrings.
function testPath(path){
  const parts=path.split('/'),file=parts.pop();
  if(parts.some(p=>/^(?:__tests__|(?:.*[._-])?(?:unit[._-]?)?tests?)$/i.test(p)))return true;
  return /(?:^test_|_test\.|[.-](?:test|spec)s?\.)/i.test(file)||
    /(?:Tests?|Specs?)\.(?:cs|vb|java|kt)$/.test(file);
}
function withoutTests(snapshot){
  const diff=snapshot.diff.filter(f=>!testPath(f.path));
  const context=snapshot.context.filter(f=>!testPath(f.path));
  const refs=Object.fromEntries(Object.entries(snapshot.refs).filter(([,r])=>
    !r.versions.some(v=>v&&testPath(v.file))));
  const routes=[];
  for(const route of snapshot.routes){
    // Removing a test caller splits its children into separate roots; never
    // invent calls between production methods that were separated by a test.
    const members=[],trees=[];
    route.steps.forEach(([p,key],i)=>{
      if(!refs[key])return;
      const parent=members[p],tree=parent?.tree??{steps:[],original:[]};
      if(!parent)trees.push(tree);
      members[i]={tree,index:tree.steps.length};
      tree.steps.push([parent?.index??-1,key]);tree.original.push(i);
    });
    for(const tree of trees){
      const original=tree.original.indexOf(route.focus);
      const focus=original>=0?original:tree.steps.findIndex(([,k])=>!refs[k].context);
      if(focus>=0)routes.push({...route,steps:tree.steps,focus});
    }
  }
  return {...snapshot,diff,context,refs,routes};
}
function indexSources(){
  for (const file of [...model.diff, ...model.context]) {
    const pair = [Object.create(null), Object.create(null)];
    for (const [a,b,left,right] of file.rows) {
      if (a) pair[0][a] = left;
      if (b) pair[1][b] = right ?? left;
    }
    sources.set(file.path, pair);
  }
  for (const ref of Object.values(model.refs)) {
    ref.versions.forEach((v,side) => {
      if (!v) return;
      const lines = sources.get(v.file)[side];
      const signature = [];
      for (let n=v.line; n<=v.sigEnd; n++) signature.push(lines[n].trim());
      v.code = signature.join(' ');
    });
  }
}
const $=id=>document.getElementById(id);
const el=(tag,cls='',text=null)=>{const x=document.createElement(tag);x.className=cls;if(text!=null)x.textContent=text;return x};
const words=text=>new Set(text.split(' '));
const keywords=words('public private protected internal static class interface struct enum delegate record readonly override sealed abstract partial int long float double decimal uint string char bool byte object boolean true false null undefined void var let const function export import from async await new is not as and or this base namespace using get set init out ref params default typeof nameof required where in def None True False pub fn func package type extends implements module');
const flowWords=words('if else elif do while return try except finally throw raise catch break continue for foreach switch case when yield goto with pass match loop range');
const lex=/\/\/.*|\/\*.*?\*\/|#.*|\$?@?"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*'|[a-zA-Z_$][\w$]*|\d+(?:\.\d+)?|\s+|=>|==|!=|>=|<=|&&|\|\||\?\?|\+\+|--|./g;
const primitives=words('string number boolean int float double char byte void bool long short object str bytes dict list tuple set unknown any');
const codeFile=path=>/\.(cs|vb|js|java|jsx|ts|tsx|py|go|rs|c|cc|cpp|hpp|h|kt|php|swift|rb|sh|sql|css)$/i.test(path);
function roleOf(t,last,next,rest){
  if(/^(?:\/\/|\/\*|#)/.test(t))return 'comment';
  if(/^(?:\$?@?"|')/.test(t))return 'string';
  if(/^\d/.test(t))return 'number';
  if(flowWords.has(t))return 'control';
  if(keywords.has(t))return 'keyword';
  if(!/^[a-zA-Z_$]/.test(t))return /^[+\-*/=!|&?%~^:<>]/.test(t)?'operator':'';
  if(last==='new')return 'type';
  if(next==='('||next==='<'&&/^<[\w., <>?]+\s*\(/.test(rest)&&last==='.')return 'method';
  if(last==='.'||next===':'||(/^[A-Z]/.test(t)&&['=','{'].includes(next)))return 'prop';
  if(/^I[A-Z]/.test(t))return 'iface';
  if(primitives.has(t))return 'keyword';
  return /^[A-Z]/.test(t)?'type':'local';
}
function paint(container,line,ranges=[],literal=false){
  const tokens=literal?[line]:line.match(lex)||[];
  let last='',at=0,idx=0,mark=null;
  for(let i=0;i<tokens.length;i++){
    const t=tokens[i],next=tokens[i+1]?.trim()||tokens[i+2]?.trim();
    const role=literal?'string':roleOf(t,last,next,next==='<'?line.slice(at+t.length):'');
    const end=at+t.length;
    while(at<end){
      while(idx<ranges.length&&at>=ranges[idx][1]){idx++;mark=null}
      const range=ranges[idx],inside=range&&at>=range[0];
      if(inside&&!mark){mark=el('span','delta');container.append(mark)}
      const stop=Math.min(end,range?range[inside?1:0]:end);
      const part=line.slice(at,stop);
      (inside?mark:container).append(role?el('span',role,part):document.createTextNode(part));
      at=stop;
    }
    if(t.trim())last=t;
  }
}
// Compare words and punctuation independently of syntax highlighting.
function changes(a,b){
  const empty=[[],[]];
  if(!a||!b||a===b)return empty;
  const tokens=s=>Array.from(s.matchAll(/[\p{L}\p{N}_$]+|=>|==|!=|>=|<=|&&|\|\||\?\?|\S/gu));
  const x=tokens(a),y=tokens(b),m=x.length,n=y.length;
  if(!m||!n||m*n>50000)return empty;
  const score=Array.from({length:m+1},()=>new Uint32Array(n+1));
  for(let i=m-1;i>=0;i--)for(let j=n-1;j>=0;j--){
    const weight=x[i][0]===y[j][0]?Math.min(10,x[i][0].length)+1:0;
    score[i][j]=Math.max(score[i+1][j],score[i][j+1],score[i+1][j+1]+weight);
  }
  let i=0,j=0,wordsInCommon=0;
  const keep=[new Set(),new Set()];
  while(i<m&&j<n){
    if(x[i][0]===y[j][0]){
      if(/\w/.test(x[i][0]))wordsInCommon++;
      keep[0].add(i++);keep[1].add(j++);
    }else if(score[i+1][j]>=score[i][j+1])i++;else j++;
  }
  if(!wordsInCommon)return empty;
  return [x,y].map((items,k)=>{
    const ranges=[];
    for(let t=0;t<items.length;t++){
      if(keep[k].has(t))continue;
      const start=items[t].index;
      while(t+1<items.length&&!keep[k].has(t+1))t++;
      ranges.push([start,items[t].index+items[t][0].length]);
    }
    return ranges;
  });
}

function marks() {
  const c=$('mark').getContext('2d');
  c.scale(3,3); c.lineWidth=1.85; c.strokeStyle='#79c1ff'; c.lineCap=c.lineJoin='round';
  c.beginPath();
  c.moveTo(4.6,12.6);c.bezierCurveTo(-2,8.8,4.3,-.8,10.2,5.6);
  c.quadraticCurveTo(16,3.3,21.8,5.6);c.bezierCurveTo(27.7,-.8,34,8.8,27.4,12.6);
  c.bezierCurveTo(32,23,24,27,16,27);c.bezierCurveTo(8,27,0,23,4.6,12.6); c.stroke();
  c.fillStyle='#91ceff';
  for(const x of [10.7,21.3]){ c.beginPath(); c.arc(x,14.3,1.35,0,2*Math.PI);c.fill() }
  c.beginPath();c.moveTo(13.6,18);c.quadraticCurveTo(16,17,18.4,18);c.quadraticCurveTo(16,22,13.6,18);c.fill();
  c.beginPath();c.moveTo(16,19);c.lineTo(16,21.4); c.stroke();
}
let selected=0,mode=document.body.dataset.mode,visible=[];
const columns=['before','after'];
const info=n=>model.refs[model.steps[n][1]];


const base=path=>path.split('/').at(-1);
function svgArrow(){
  const arrow=el('span','pivot');
  const icon=svg('svg',{viewBox:'0 0 20 20','aria-hidden':true},arrow);
  svg('path',{d:'M2 10h15m-5-5 5 5-5 5'},icon);
  return arrow;
}
const vp=$('viewport'),world=$('world'),nodes=$('nodes'),edges=$('edges');
const NS='http://www.w3.org/2000/svg';
let board=null,drag=null,blockClick=false,trace=null;
const pos=(x,y,r=6)=>({x,y,r});
const setPos=(node,x,y)=>{node.style.left=x+'px';node.style.top=y+'px'};
function svg(tag,attrs,parent=edges){
  const node=document.createElementNS(NS,tag);
  for(const [k,v] of Object.entries(attrs))node.setAttribute(k,v);
  parent.append(node);return node;
}

let changesInView=[];
// Keep each tree's parents and diff target local when placing it on the shared canvas.
function buildMap(){
  const steps=[],sections=[];
  let previousFile;
  for(const path of routes){
    const start=steps.length,focus=start+path.focus;
    for(const [parent,key] of path.steps)steps.push([parent<0?-1:start+parent,key,focus]);
    const file=model.refs[steps[focus][1]].file;
    const heading=model.automatic?(previousFile===file?'':file):path.title;
    sections.push({start,end:steps.length,heading});
    previousFile=file;
  }
  model.steps=steps;
  model.sections=sections;
}

function groupHeading(section){
  const title=el('h3','mapHeading');
  if(model.automatic){
    const name=base(section.heading);
    const directory=section.heading.slice(0,-name.length);
    const mark=el('i','fileMark');
    mark.setAttribute('aria-hidden','true');
    title.append(mark);
    if(directory)title.append(el('span','directory',directory));
    title.append(name);
  }else{
    title.classList.add('manual');
    title.textContent=section.heading;
  }
  nodes.append(title);
  return title;
}
function selectable(node,n){
  if(model.proposal){
    node.onclick=e=>{
      if(e.detail&&(blockClick||e.detail>1))return;
      if(trace===n)clearTrace();else choose(n);
    };
    return;
  }
  node.onclick=e=>{
    if(e.detail&&blockClick)return;
    if(e.detail>1)return;
    clearTimeout(clickTimer);
    if(node.classList.contains('plot')){
      if(e.detail)clickTimer=setTimeout(()=>toggleBody(n),210);
      else toggleBody(n);
    }
    else if(expanded&&callPath(n).includes(expanded.n)){
      expanded.target=n;
      highlight();
    }else choose(n);
  };
  node.ondblclick=e=>{
    if((!e.detail||!blockClick)&&e.button===0){clearTimeout(clickTimer);selected=n;switchTo('diff',true,e.target.closest('.decl.before')?0:1)}
  };
}
// Each caller has one vertical guide. Only the horizontal branches are clickable.
function wire(a,b,n){
  const bend=15,end=b.x-b.r-7,turn=b.y-bend;
  const stem='M'+a.x+' '+(a.y+a.r+4)+' V'+turn;
  const curve='q0 '+bend+' '+bend+' '+bend+' H'+(end-8);
  const g=svg('g',{class:'wire into','data-edge':n});
  svg('path',{class:'stem',d:stem},g);
  svg('path',{class:'road',d:'M'+a.x+' '+turn+' '+curve},g);
  svg('path',{class:'tip',d:'M'+end+' '+b.y+' l-10 -5.4 v10.8 z'},g);
  const hit=svg('path',{class:'hit',d:'M'+(a.x+bend)+' '+b.y+' H'+end},g);
  selectable(hit,n);
  board.wires.push({g,n,kind:'into',d:stem+' '+curve,target:b});
  const parent=model.steps[n][0];
  if(board.children[parent].at(-1)===n)svg('path',{class:'rail',d:stem},board.rails);
}
function endOfBody(a,n){
  const y=Math.max(a.y+a.r+13,board.body.offsetTop+board.body.offsetHeight-10);
  const d='M'+a.x+' '+(a.y+a.r+4)+' V'+(y-8)+' q0 8 8 8 h10';
  const target=pos(a.x+18,y,3.2);
  const g=svg('g',{class:'wire terminal'});
  svg('path',{class:'road',d},g);
  svg('circle',{class:'tip',cx:target.x,cy:target.y,r:target.r},g);
  board.wires.push({g,n,kind:'end',d,target});
}

function diffRef(i){
  if(!routes.length) return null;
  while(info(i).context){
    const parent=model.steps[i][0];
    if(parent<0)return info(model.steps[i][2]);
    i=parent;
  }
  return info(i);
}
function signatureLine(text,kind,ranges=[]){
  const row=el('span','decl '+kind);
  row.append(el('span','sigMark',kind==='before'?'−':kind==='after'?'+':'='));
  const code=el('code');
  paint(code,text,ranges);row.append(code);return row;
}
function renderSignature(n){
  const r=info(n),[a,b]=r.versions,mode=r.helper?'helper':r.changed?'changed':'same';
  const item=el('button','plot mapNode '+mode);
  item.dataset.index=n;item.type='button';item.setAttribute('aria-pressed','false');
  const hub=el('span','hub'),dot=el('span','dot',r.changed?changesInView.indexOf(n)+1:'');
  hub.append(dot);item.append(hub);
  const name=r.owner;
  const group=el('span','methodGroup');
  {
    const label=el('span','methodLabel');
    label.append(name);
    if(a && a.file!==b.file) label.append(el('span','badge move','from'),el('span','oldOwner',a.owner));
    if(r.helper)label.append(el('span','badge fresh','new'));
    else if(!r.changed)label.append(el('span','badge',r.edited?'same signature · body changed':'unchanged'));
    group.append(label);
  }
  const diff=r.changed?changes(a.code,b.code):[[],[]];
  group.append(signatureLine(b.code,mode==='same'?'context':'after',diff[1]));
  if(r.changed){
    const old=signatureLine(a.code,'before',diff[0]);
    old.title=model.proposal?'Current · '+r.source:'Click for inline changes · Double-click for '+base(a.file)+' in the diff';
    group.append(old);
  }
  item.append(group);
  const status=r.helper?'New helper':r.changed?'Changed signature':r.edited?'Body changed':'Unchanged';

  item.title=model.proposal?(r.source||'New in '+r.file)+' · Click to trace calls':
    name+' · '+status+' · Click to expand · Double-click for diff';
  selectable(item,n);
  nodes.append(item);board.buttons[n]=item;
  return item;
}
// A file may occur below another file's entry point, or in several paths.
function fileIndex(){
  const files=new Map(model.diff.map(({path},index)=>[path,{path,index,paths:[]}]));
  for(const section of model.sections){
    const hits=new Map();
    for(let i=section.start;i<section.end;i++){
      const ref=info(i);
      if(ref.context||!files.has(ref.file))continue;
      if(!hits.has(ref.file))hits.set(ref.file,[]);
      hits.get(ref.file).push(i);
    }
    for(const [file,steps] of hits){
      const target=steps.find(i=>info(i).changed||info(i).edited||info(i).helper)??steps[0];
      files.get(file).paths.push({section,steps,target});
    }
  }
  return [...files.values()];
}
function focusPath(section,target){
  $('coverageDialog').close();
  choose(target);
  const buttons=board.buttons.slice(section.start,section.end);
  const top=(board.headings.get(section.start)??buttons[0]).offsetTop;
  const last=buttons.at(-1);
  const height=last.offsetTop+last.offsetHeight-top;
  const width=Math.max(...buttons.map(b=>b.offsetLeft+b.offsetWidth));
  const zoom=Math.max(.85,Math.min(1.1,(vp.clientHeight-50)/height,(vp.clientWidth-60)/width));
  Object.assign(board,{fit:false,overview:false,zoom});
  vp.classList.toggle('reading',canScroll());
  positionView(Math.max(28,(vp.clientWidth-width*zoom)/2),24-top*zoom);
  const button=board.buttons[target];
  button.focus({preventScroll:true});
  reveal(button);
}
function listCoverage(){
  const query=$('coverageQuery').value.trim().toLowerCase();
  const list=$('coverageList');
  list.replaceChildren();
  const files=fileIndex().filter(f=>f.path.toLowerCase().includes(query)||
    f.paths.some(p=>p.steps.some(i=>info(i).method.toLowerCase().includes(query))));
  for(const mapped of [false,true]){
    const group=files.filter(f=>!!f.paths.length===mapped);
    if(!group.length)continue;
    list.append(el('h3','',(mapped?'On the map':'Outside the map')+' · '+group.length));
    for(const {path,index,paths} of group){
      const row=el('div','coverageRow');
      const diff=el('button','fileDiff','Diff →');
      diff.setAttribute('aria-label','Open diff for '+path);
      diff.onclick=()=>{
        $('coverageDialog').close();
        switchTo('diff');
        goFile(index);
        $('mapMode').focus();
      };
      row.append(el('span','',path),diff);
      for(const {section,steps,target} of paths){
        const match=steps.find(i=>query&&info(i).method.toLowerCase().includes(query));
        if(match===undefined&&!path.toLowerCase().includes(query))continue;
        const hit=match??target;
        const chain=callPath(hit).map(i=>info(i).method+'()').join(' → ');
        const jump=el('button','pathJump',chain);
        const root=info(section.start);
        if(root.file!==path)jump.append(el('small','',' from '+root.file));
        jump.onclick=()=>focusPath(section,hit);
        row.append(jump);
      }
      list.append(row);
    }
  }
  if(!files.length)list.append(el('p','','No matching files or functions.'));
  list.scrollTop=0;
}
$('coverage').onclick=()=>{
  $('coverageHint').textContent=(model.limited?'Partial map. ':'')+
    'Choose a path to trace it. A mapped file can still have changes outside the map.';
  $('coverageQuery').value='';
  listCoverage();
  $('coverageDialog').showModal();
  syncPulse();
};
$('coverageQuery').oninput=listCoverage;
$('closeCoverage').onclick=()=>$('coverageDialog').close();
$('coverageDialog').onclose=()=>$('coverageList').replaceChildren();

function drawMap(){
  nodes.replaceChildren();
  changesInView=visible.filter(n=>info(n).changed);
  const same=visible.filter(n=>!info(n).helper&&!info(n).changed);
  const files=new Set(visible.filter(i=>!info(i).context).map(i=>info(i).file));
  const coverage=files.size===model.diff.length?files.size+(files.size===1?' file':' files'):
    files.size+' of '+model.diff.length+' files';
  $('coverage').hidden=!model.automatic;
  $('question').hidden=!!model.automatic;
  if(model.automatic)$('coverage').textContent=coverage+' mapped ▾';
  $('question').textContent=model.proposal?model.proposal.title:
    routes.length>1?coverage+' mapped':routes[0].title;
  const added=visible.length-changesInView.length-same.length;
  const bodies=same.filter(i=>info(i).edited).length,context=same.length-bodies;
  const kind=model.automatic?(model.limited?'Partial map':'Inferred calls'):routes.length>1?routes.length+' flows':'';
  $('mapCounts').textContent=[kind,changesInView.length&&changesInView.length+' changed',
    bodies&&bodies+(bodies===1?' body changed':' bodies changed'),added&&added+' new',
    context&&context+' for context'].filter(Boolean).join('   ·   ');
  const camera=board;
  board={buttons:[],labels:[],wires:[],headings:new Map(),children:visible.map(()=>[]),x:0,y:0,zoom:1,fit:true};
  for(const [i,[p]] of model.steps.entries())if(p>=0)board.children[p].push(i);
  for(const section of model.sections){
    if(routes.length>1&&section.heading)board.headings.set(section.start,groupHeading(section));
    for(let i=section.start;i<section.end;i++)renderSignature(i);
  }
  vp.classList.toggle('reading',canScroll());
  layoutSignatures();
  if(camera&&camera.width===vp.clientWidth&&camera.height===vp.clientHeight){
    const {x,y,zoom,fit,overview}=camera;
    Object.assign(board,{zoom,fit,overview});
    positionView(x-camera.scroll[0],y-camera.scroll[1]);
  }else fitAll();
  highlight();
  showMapUpdates();
}
function layoutSignatures(){
  stopPulse();
  edges.replaceChildren();
  nodes.querySelectorAll('#inlineBody').forEach(node=>node.remove());
  board.rails=svg('g',{class:'guides'});
  board.wires=[];board.labels=[];board.body=null;
  board.indent=vp.clientWidth<600?60:117;
  let bottom=0;
  function visit(n,depth,end,parent=null){
    const x=depth*board.indent;
    const r=info(n),button=board.buttons[n];
    const h=button.offsetHeight,head=pos(x,bottom+h/2,r.helper?7:r.changed?17:9);
    setPos(button,head.x,head.y);board.labels.push({node:button,n,c:head});
    if(parent)wire(parent,head,n);
    bottom+=h;
    const opened=expanded?.n===n;
    if(!model.proposal)button.setAttribute('aria-expanded',String(opened));
    if(opened){
      const body=makeBody(n);
      button.after(body);
      setPos(body,x+button.querySelector('.methodGroup').offsetLeft-17,bottom-3);
      board.body=body;
      bottom+=body.offsetHeight;
      if(!board.children[n].length&&r.bodyRows.length)endOfBody(head,n);
    }
    for(const i of board.children[n]){
      bottom+=info(i).helper?6:13;
      visit(i,depth+1,end,head);
      if(board.labels.length<end)bottom+=board.children[i].length?26:6;
    }
  }
  for(const {start,end} of model.sections){
    const heading=board.headings.get(start);
    if(start)bottom+=heading?50:22;
    if(heading){
      setPos(heading,-16,bottom);
      bottom+=heading.offsetHeight+5;
    }
    visit(start,0,end);
  }
  board.bottom=bottom+3;
  board.right=Math.max(0,...board.buttons.map(b=>b.offsetLeft-17+b.offsetWidth),
    ...Array.from(board.headings.values(),h=>h.offsetLeft+h.offsetWidth));
}
const extent=$('extent');
let expanded=null,clickTimer=0;
function methodSource(v,side){
  if(!v)return [];
  const lines=sources.get(v.file)[side], body=Object.create(null);
  const indent=lines[v.line].match(/^\s*/)[0];
  for(let i=v.sigEnd+1;i<=v.end;i++){
    body[i]=lines[i].startsWith(indent)?lines[i].slice(indent.length):lines[i];
  }
  return body;
}
function makeBody(n){
  const r=info(n),v=r.versions[1],src=r.versions.map(methodSource);
  const body=el('div',r.helper?'sourceBody newBody':'sourceBody');
  body.id='inlineBody';
  body.style.fontSize=expanded.fontSize+'px';
  body.setAttribute('role','region');
  body.setAttribute('aria-label','Inline changes to '+v.owner+'.'+r.method);
  const literal=[false,false];
  for(const [a,b,pair] of r.bodyRows){
    const side=b?1:0,kind=a&&b?'same':b?'after':'before';
    const line=el('code','bodyLine '+kind);
    if(a)line.dataset.before=a;
    if(b)line.dataset.after=b;
    const code=src[side][b||a],quote=code.includes('"""');
    let ranges=[];
    if(pair)ranges=changes(src[0][a||pair],src[1][b||pair])[side];
    paint(line,code,ranges,literal[side]&&!quote);
    if(quote){
      if(a)literal[0]=!literal[0];
      if(b)literal[1]=!literal[1];
    }
    body.append(line);
  }
  return body;
}
function canScroll(){return !!expanded||routes.length>1||board.zoom>fitZoom()}
function setExtent(left,top){
  if(!canScroll()){
    extent.style.removeProperty('height');extent.style.removeProperty('width');
    return;
  }
  const right=Math.max(board.right,board.body?board.body.offsetLeft+board.body.offsetWidth:0);
  const height=Math.ceil(26+board.y+board.bottom*board.zoom);
  const width=Math.ceil(5+board.x+right*board.zoom);
  extent.style.height=Math.max(height,top?vp.offsetHeight+top:0)+'px';
  extent.style.width=Math.max(width,left?vp.offsetWidth+left:0)+'px';
}
// The map's visible origin is its translation minus the scroll position.
// Use native scroll offsets for negative positions so all the code stays reachable.
function positionView(x,y){
  const left=canScroll()?Math.max(0,Math.ceil(17*board.zoom+5-x)):0;
  const top=canScroll()?Math.max(0,Math.ceil(5-y)):0;
  board.x=x+left;board.y=y+top;
  transform(left,top);
  if(!canScroll())return;
  vp.scrollTo({left,top,behavior:'instant'});
  // Native scrolling rounds to physical pixels on scaled displays.
  if(vp.scrollLeft!==left||vp.scrollTop!==top){
    board.x=x+vp.scrollLeft;board.y=y+vp.scrollTop;
    transform(left,top);
  }
}
// Reframe an open body after a resize. Toggling keeps the signature anchored.
function framePath(){
  if(!expanded||mode!=='map')return;
  const rect=vp.getBoundingClientRect();
  const sig=board.buttons[expanded.n].getBoundingClientRect();
  const body=board.body.getBoundingClientRect();
  const start=vp.scrollTop+sig.top-rect.top-18;
  const end=vp.scrollTop+body.bottom-rect.top+30-vp.clientHeight;
  const trim=Math.max(0,Math.min(board.y-12,board.y+(board.bottom*board.zoom-vp.clientHeight)/2));
  let top=Math.min(start,Math.max(trim,end,vp.scrollTop));
  // Leave the nearest caller readable at the top when the whole body fits.
  for(const button of board.buttons.slice(0,expanded.n)){
    const box=button.getBoundingClientRect();
    const y=vp.scrollTop+box.top-rect.top;
    if(top<=y-9||top>=y+box.height+2)continue;
    top=y-9>=end-22?y-9:Math.min(start,y+box.height+5);
    break;
  }
  if(routes.length===1&&expanded.n===routes[0].focus&&routes[0].focus===1){
    top=Math.max(0,board.y-15);
  }
  const left=Math.max(0,Math.min(vp.scrollLeft,vp.scrollLeft+sig.left-rect.left-22));
  vp.scrollTo({top,left,behavior:'instant'});
}
function callPath(n){
  const path=[];
  for(let i=n;i!=null&&i>=0;i=model.steps[i][0])path.push(i);
  return path.reverse();
}
function changeBody(n,open,animate,restore=null){
  clearTimeout(clickTimer);
  const button=board.buttons[n],before=button.getBoundingClientRect();
  const anchor=expanded?.anchor;
  if(open){
    const previous=restore?.target??expanded?.target??trace;
    const target=previous!==n&&callPath(previous).includes(n)?previous:board.children[n][0]??n;
    const fontSize=restore?.fontSize??expanded?.fontSize??Math.min(17,13/board.zoom);
    $('lostPath').hidden=true;
  selected=trace=n;
    expanded={n,target,anchor:{left:before.left,top:before.top},fontSize};
  }else{
    expanded=null;trace=null;
  }
  vp.classList.toggle('reading',canScroll());
  if(mode!=='map')return;
  layoutSignatures();
  highlight();
  // Compensate for the previous body disappearing above this button, including
  // scroll offset changes when the expanded content no longer needs scrollbars.
  const after=button.getBoundingClientRect(),bounds=vp.getBoundingClientRect();
  let {left,top}=before;
  if(!open){
    // Esc can be used far down a body, with its signature entirely offscreen.
    if(before.bottom<=bounds.top||top>=bounds.bottom)top=anchor.top;
    if(before.right<=bounds.left||left>=bounds.right)left=anchor.left;
  }
  positionView(board.x-vp.scrollLeft+(left-after.left),board.y-vp.scrollTop+(top-after.top));
  if(animate&&open)board.body.classList.add('arriving');
}
function collapseBody(){
  clearTimeout(clickTimer);
  if(expanded)changeBody(expanded.n,false,false);
}
function toggleBody(n,animate=true){
  changeBody(n,expanded?.n!==n,animate);
}

function updateHint(path){
  const r=info(selected),focus=diffRef(selected);
  const compact=vp.clientWidth<745;
  $('clear').hidden=trace===null;
  $('clear').firstChild.textContent=expanded?'Collapse ':'Clear trace ';
  $('clear').title=expanded?'Collapse function  Esc':'Clear trace  Esc';
  if(model.proposal){
    $('activeNode').textContent=trace===null?'':r.source||'New in '+r.file;
    const hint=compact?'Tap a signature to trace calls   ·   Drag to pan':
      'Dashed arrows show planned calls   ·   Click to trace   ·   Wheel to zoom   ·   Middle-drag to pan';
    $('traceNote').textContent=trace===null?hint:'Esc clears the trace';
    return;
  }
  $('activeNode').textContent=trace===null?'':base(r.file)+'  ·  '+r.versions[1].line;
  $('goCode').textContent=r.context?'Related diff →':'Open diff →';
  $('goCode').title='Go to '+base(focus.file)+' line '+focus.versions[1].line;
  const status=$('traceNote');
  if(trace===null){
    status.textContent=compact?'Tap a signature to expand   ·   Drag to pan':
      'Click to expand   ·   Click an arrow to trace   ·   ↑ ↓ next change   ·   Double-click for diff';
    return;
  }
  status.replaceChildren();
  for(const [index,i] of path.entries()){
    if(index)status.append('  →  ');
    status.append(el('code',i===selected?'currentName':'',info(i).method));
  }
  if(expanded){
    const v=r.versions[1];
    $('activeNode').textContent=base(v.file)+'  ·  '+v.line+'–'+v.end;
    const plus=r.bodyRows.filter(row=>!row[0]).length,minus=r.bodyRows.filter(row=>!row[1]).length;
    if(plus||minus)status.append('   ·   ',el('code','bodyAdded','+'+plus),'  ',el('code','bodyRemoved','−'+minus));
    status.append('   ·   Wheel to zoom   ·   Middle-drag to pan   ·   Esc to collapse');
    return;
  }
  const next=board.children[selected];
  if(path.length===1&&next.length){
    status.append('  →  ');
    next.forEach((j,k)=>{if(k)status.append(', then ');status.append(el('code','',info(j).method))});
  }
  if(!next.length&&r.context)status.append('   ·   unchanged');
}
const reducedMotion=window.matchMedia('(prefers-reduced-motion: reduce)');
let paused=reducedMotion.matches,pulse=null;
const trail=[64,49,24,.1];

// Only the traced edges get a moving highlight. One pulse travels down the
// path in order, with a short ring at each destination.
function makePulse(wires){
  const layer=svg('g',{class:'pulseLayer','pointer-events':'none'});
  let time=0;
  const parts=wires.map(({d,target})=>{
    const group=svg('g',{class:'runner',opacity:0},layer);
    const paths=trail.map(()=>svg('path',{d},group));
    const length=paths[0].getTotalLength();
    for(const [i,path] of paths.entries())path.setAttribute('stroke-dasharray',trail[i]+' '+(length+65));
    const ring=svg('circle',{cx:target.x,cy:target.y,class:'arrival',opacity:0},layer);
    const duration=Math.min(1600,Math.max(315,105+length*1.48));
    const start=time;
    time+=duration+35;
    return {group,paths,ring,length,radius:target.r,start,duration};
  });
  return {layer,parts,cycle:time+310,elapsed:0,previous:null,frame:0};
}
function advancePulse(now){
  const p=pulse;
  if(!p)return;
  if(p.previous!==null)p.elapsed=(p.elapsed+Math.min(85,now-p.previous))%p.cycle;
  p.previous=now;
  for(const part of p.parts){
    const dt=p.elapsed-part.start,t=dt/part.duration;
    const moving=t>=0&&t<1;
    if(moving){
      part.group.style.opacity=String(Math.min(1,t*12,(1-t)*21));
      for(const [i,path] of part.paths.entries())path.setAttribute('stroke-dashoffset',trail[i]-t*part.length);
    }else if(part.moving)part.group.style.opacity='0';
    part.moving=moving;
    const u=(dt-part.duration+35)/265;
    const arriving=u>=0&&u<1;
    if(arriving){
      part.ring.style.opacity=String(Math.min(1,u*6)*(1-u));
      part.ring.setAttribute('r',part.radius+1.8+9*u);
    }else if(part.arriving)part.ring.style.opacity='0';
    part.arriving=arriving;
  }
  p.frame=requestAnimationFrame(advancePulse);
}
function stopPulse(){
  if(!pulse)return;
  if(pulse.frame)cancelAnimationFrame(pulse.frame);
  pulse.layer.remove();
  pulse=null;
}
function syncPulse(){
  const button=$('pauseTrace');
  const active=mode==='map'&&board?.active?.length;
  button.hidden=!active;
  button.textContent=paused?'Play':'Pause';
  button.title=paused?'Play path animation':'Pause path animation';
  if(!active||paused||document.hidden||document.querySelector('dialog[open]')){
    if(pulse?.frame)cancelAnimationFrame(pulse.frame);
    if(pulse){pulse.frame=0;pulse.previous=null}
    return;
  }
  pulse??=makePulse(board.active);
  if(!pulse.frame)pulse.frame=requestAnimationFrame(advancePulse);
}
$('pauseTrace').onclick=()=>{paused=!paused;syncPulse()};
reducedMotion.addEventListener?.('change',e=>{if(e.matches){paused=true;syncPulse()}});
document.addEventListener('visibilitychange',syncPulse);
for(const dialog of document.querySelectorAll('dialog'))dialog.addEventListener('close',syncPulse);

function highlight(){
  stopPulse();
  const path=callPath(expanded?.target??trace);
  const lit=new Set(path.slice(1));
  if(trace!==null&&(path.length===1||model.proposal)){
    for(const child of board.children[trace])lit.add(child);
  }
  for(const {node,n} of board.labels){
    const chosen=path.at(-1)===n;
    node.classList.toggle('selected',chosen);
    node.classList.toggle('upstream',!chosen&&path.includes(n));
    node.setAttribute('aria-pressed',String(chosen));
  }
  board.active=board.wires.filter(({g,n,kind})=>{
    const active=kind==='end'?trace===n:lit.has(n);
    g.classList.toggle('lit',active);
    return active;
  });
  syncPulse();
  updateHint(path);
}
function choose(n,focus=false){
  collapseBody();
  $('lostPath').hidden=true;
  selected=trace=n;
  highlight();
  if(focus){const b=board.buttons[n];b.focus({preventScroll:true});reveal(b)}
}
function clearTrace(){if(expanded){collapseBody();return}trace=null;highlight()}
$('clear').onclick=clearTrace;

function transform(left=0,top=0){
  setExtent(left,top);
  const {x,y,zoom}=board;
  board.width=vp.clientWidth;board.height=vp.clientHeight;
  world.style.transform='translate('+x+'px,'+y+'px) scale('+zoom+')';
  vp.style.backgroundPosition=x+'px '+y+'px';vp.style.backgroundSize=22*zoom+'px '+22*zoom+'px';
  $('percent').textContent=Math.round(zoom*100)+'%';
  $('fit').textContent=board.overview?'Read':'Fit all';
  $('fit').title=board.overview?'Return to reading size':'Fit all signatures  Home';
}
function fitZoom(){
  return Math.min(1,Math.max(1,vp.clientWidth-58)/(board.right+17),Math.max(1,vp.clientHeight-54)/board.bottom);
}
function fitAll(overview=true){
  if(expanded)collapseBody();
  const w=board.right+17,h=board.bottom;
  const fit=fitZoom();
  // Fit the whole map by default; Read is an explicit switch to larger text.
  const reading=routes.length>1?Math.max(.85,fit):fit;
  board.overview=overview&&reading>fit;
  board.zoom=overview?fit:reading;
  vp.classList.toggle('reading',canScroll());
  board.fit=true;
  const z=board.zoom;
  const margin=vp.clientWidth<600?12:24;
  positionView(Math.max(margin,(vp.clientWidth-w*z)/2)+17*z,Math.max(22,(vp.clientHeight-h*z)/2));
  showMapUpdates();
}
function reveal(b){
  const a=vp.getBoundingClientRect(),p=b.getBoundingClientRect();
  const zoom=board.zoom;
  if(p.left>=a.left&&p.right<=a.right&&p.top>=a.top&&p.bottom<=a.bottom&&zoom>.65)return;
  const next=zoom>.65?zoom:Math.max(.85,Math.min(1.08,(vp.clientWidth-20)/b.offsetWidth));
  board.zoom=next;board.fit=false;board.overview=false;
  const x=next===zoom&&p.left>=a.left&&p.right<=a.right?board.x-vp.scrollLeft:
    Math.max(20,(vp.clientWidth-next*b.offsetWidth)/2)-next*(b.offsetLeft-17);
  positionView(x,vp.clientHeight/2-next*b.offsetTop);
  showMapUpdates();
}
function scaleBy(by,x=vp.clientWidth/2,y=vp.clientHeight/2){
  const target=Math.min(3.2,Math.max(Math.min(.09,fitZoom()),board.zoom*by));
  clearTimeout(clickTimer);
  const ratio=target/board.zoom;
  board.zoom=target;board.fit=false;board.overview=false;
  positionView(x-(x+vp.scrollLeft-board.x)*ratio,y-(y+vp.scrollTop-board.y)*ratio);
  showMapUpdates();
}
$('fit').onclick=()=>fitAll(!board.overview);
$('plus').onclick=()=>scaleBy(1.2);$('minus').onclick=()=>scaleBy(1/1.2);
vp.addEventListener('wheel',e=>{
  if(e.ctrlKey||e.metaKey||!e.deltaY)return;
  e.preventDefault();
  if(drag)return;
  const rect=vp.getBoundingClientRect();
  scaleBy(Math.exp(-Math.sign(e.deltaY)*.12),e.clientX-rect.left,e.clientY-rect.top);
},{passive:false});
for(const name of ['mousedown','auxclick'])vp.addEventListener(name,e=>{if(e.button===1)e.preventDefault()},{capture:true});
function stopDrag(){
  const old=drag;drag=null;vp.classList.remove('moving');
  if(old&&old.el.hasPointerCapture(old.id))old.el.releasePointerCapture(old.id);
}
vp.onpointerdown=e=>{
  if(e.button===0&&(e.target.closest('#inlineBody')||e.target===vp&&(e.offsetX>=vp.clientWidth||e.offsetY>=vp.clientHeight)))return;
  if(e.button===1)e.preventDefault();
  if((e.button!==1&&e.button!==0)||drag)return;
  clearTimeout(clickTimer);
  blockClick=false;
  const el=e.button===1?vp:e.target.closest('.decl,.plot,.hit')||vp;
  drag={id:e.pointerId,el,x:e.clientX,y:e.clientY,ox:board.x-vp.scrollLeft,oy:board.y-vp.scrollTop,middle:e.button===1};
  el.setPointerCapture(e.pointerId);
  if(drag.middle)vp.classList.add('moving');
};
vp.onpointermove=e=>{
  if(!drag||e.pointerId!==drag.id)return;
  if(drag.middle&&!(e.buttons&4)){stopDrag();return}
  const dx=e.clientX-drag.x,dy=e.clientY-drag.y;
  if(!blockClick&&Math.hypot(dx,dy)<3)return;
  board.fit=false;blockClick=true;vp.classList.add('moving');
  positionView(drag.ox+dx,drag.oy+dy);
  showMapUpdates();
};
vp.onpointerup=vp.onpointercancel=vp.onlostpointercapture=e=>{if(drag?.id===e.pointerId)stopDrag()};
vp.onclick=e=>{if(!e.target.closest('.decl,.plot,.hit,#inlineBody')&&!blockClick)clearTrace()};
window.addEventListener('blur',stopDrag);
window.addEventListener('resize',()=>{if(mode==='map'&&board){
  stopDrag();
  if(board.width===vp.clientWidth&&board.height===vp.clientHeight)return;
  if(expanded){const old=expanded;collapseBody();fitAll(false);changeBody(old.n,true,false,old);framePath()}
  else if((vp.clientWidth<600)!==(board.indent===60)){layoutSignatures();fitAll(!!board.overview);highlight()}
  else if(board.fit)fitAll(!!board.overview);
  else positionView(board.x-vp.scrollLeft,board.y-vp.scrollTop);
}});
const reviews=new Map();
let review=null,splitView=false,listOpen=true,readers=[],groupOffsets=[];
function sectionAt(f,line){
  return f.rows[line]?.section??0;
}
function prepare(file){
  const groups=[],triple=[false,false];
  if(file.note){
    const row={text:[file.note,file.note],numbers:[null,null],literal:[false,false],ranges:[[],[]],changed:false};
    return {...file,rows:[row],groups:[{start:0,end:0}],sections:[[0,0,file.note]],edits:[{first:0,count:1}]};
  }
  let section=0;
  const edits=file.sections.map(()=>({first:0,count:0}));
  const rows=file.rows.map(([a,b,left,right],n)=>{
    while(section+1<file.sections.length&&file.sections[section+1][0]<=n)section++;
    if(n===file.sections[section][0])edits[section].first=groups.length;
    const changed=!a||!b||right!==undefined;
    const text=[a?left:null,b?right??left:null];
    if(changed){
      if(!groups.length||n-groups.at(-1).end>1||!edits[section].count){
        groups.push({start:n,end:n});
        edits[section].count++;
      }
      else groups.at(-1).end=n;
    }
    const literal=text.map((s,i)=>{
      if(s?.includes('"""')){triple[i]=!triple[i];return false}
      return triple[i];
    });
    return {text,section,changed,numbers:[a||null,b||null],literal};
  });
  return {...file,rows,groups,edits};
}
// File lists only need metadata. Prepare line pairs on the first visit.
function currentFile(){
  const file=review.files[review.file];
  if(file.groups)return file;
  return review.files[review.file]=prepare(file);
}
function selectSection(index){
  review.matchSide=null;
  const f=currentFile();
  review.section=index;
  review.line=f.sections[index][0];
  review.group=Math.min(f.edits[index].first,f.groups.length-1);
}
function selectChange(index){
  review.matchSide=null;
  review.line=null;
  review.group=index;
  review.section=sectionAt(currentFile(),currentFile().groups[index].start);
}
function stats(target,added,removed){
  target.replaceChildren(el('span','added','+'+added),el('span','removed','−'+removed));
}
function fileKind(f){return f.kind}
function refreshDiff(next){
  if(mode!=='diff'||!review||routes.length||next.routes.length||$('hideTests').checked)return false;
  const path=currentFile().path,index=next.diff.findIndex(f=>f.path===path);
  if(index<0||!currentFile().version||currentFile().version!==next.diff[index].version)return false;
  // A change elsewhere should not disturb this selection, focus, scroll, or help dialog.
  const old=new Map(review.files.map((f,i)=>[f.path,{file:f,seen:review.viewed.has(i)}]));
  const viewed=new Set();
  const files=next.diff.map((file,i)=>{
    const previous=old.get(file.path);
    if(previous&&previous.file.version===file.version){
      if(previous.seen)viewed.add(i);
      return previous.file;
    }
    return file;
  });
  reviews.clear();sources.clear();fullReview=model=next;
  Object.assign(review,{files,file:index,viewed});reviews.set(model,review);
  $('diffMode').querySelector('.fullCount').textContent=files.length+(files.length===1?' file':' files');
  $('filePosition').textContent=(index+1)+' / '+files.length;
  $('meta').replaceChildren(...[model.labels[0],svgArrow(),model.labels[1]]);
  for(const tag of $('sideNames').querySelectorAll('code')){
    const heading=tag.parentElement.classList;
    tag.textContent=heading.contains('before')?model.labels[0]:heading.contains('after')?model.labels[1]:model.labels.join('  →  ');
  }
  drawFileList();updateViewed();showPosition();
  return true;
}
function openDiff(force,side=1){
  if(!reviews.has(model)){
    const files=model.diff.slice();
    reviews.set(model,{files,file:0,group:0,source:-1,viewed:new Set()});
  }
  review=reviews.get(model);
  const resume=force&&board?null:review.resume;
  review.resume=null;
  if(resume){
    review.source=selected;
    review.file=resume.index;
    const f=currentFile();
    const target=f.rows.findIndex(r=>r.numbers[resume.selectedSide]===resume.selectedLine);
    selectSection(target>=0?sectionAt(f,target):Math.min(resume.section,f.sections.length-1));
    if(target>=0){
      const edit=f.groups.findIndex(g=>g.start<=target&&target<=g.end);
      if(edit>=0)selectChange(edit);
      else review.line=target;
    }
  }else if(force||review.source!==selected){
    // Direct entry starts at the first file. Only follow a selection made on the map.
    const ref=board?diffRef(selected):null;
    review.source=selected;
    if(!ref){
      selectSection(0);
    }else{
      if(!ref.versions[side])side=1;
      const v=ref.versions[side];
      review.file=Math.max(0,review.files.findIndex(f=>f.path===v.file));
      const file=currentFile(),start=file.rows.findIndex(row=>row.numbers[side]===v.line);
      selectSection(sectionAt(file,start));
      if(start>=0)review.line=start;
    }
  }
  drawFileList();
  drawFile();
  if(resume && !resume.fromMap){
    const file=currentFile();
    const index=file.rows.findIndex(r=>r.numbers[resume.side]===resume.number);
    const view=readers[0];
    const y=index>=0&&Number.isFinite(resume.offset)?view.topOf(index,resume.side)+resume.offset:resume.top;
    readers.forEach((v,i)=>v.scrollTo(resume.left[i]??0,y));
  }
}
function drawFileList(){
  const list=$('changedFiles');list.replaceChildren();
  let plus=0,minus=0;
  const counts=new Map();
  for(const file of review.files){
    const name=base(file.path);
    counts.set(name,(counts.get(name)||0)+1);
  }
  for(const [i,file] of review.files.entries()){
    plus+=file.added;minus+=file.removed;
    const button=el('button','fileItem');button.title=file.path;
    button.setAttribute('aria-label',file.path);
    const num=el('span','numstat');stats(num,file.added,file.removed);
    const type=fileKind(file);
    const name=base(file.path),label=el('span','baseName',name);
    if(counts.get(name)>1){
      label.append(el('small','fileFolder',file.path.slice(0,-name.length)||'./'));
    }
    button.append(el('span','fileKind '+type,type),label,num);
    button.onclick=()=>goFile(i);
    list.append(button);
  }
  stats($('overallStats'),plus,minus);
  $('fileCount').textContent=review.files.length+(review.files.length===1?' file':' files');
  toggleList(listOpen);
}
function updateViewed(){
  const seen=review.viewed,viewed=seen.has(review.file),total=review.files.length;
  $('viewFlag').setAttribute('aria-pressed',String(viewed));
  $('viewFlag').title=(viewed?'Mark file unviewed':'Mark file viewed')+'  V';
  $('viewCount').textContent=seen.size+' of '+total+' viewed';
  $('nextUnread').disabled=seen.size===total;
  $('nextUnread').textContent=seen.size===total?'All viewed':'Next unviewed →';
  for(const [i,b] of Array.from($('changedFiles').children).entries()){
    b.setAttribute('aria-current',String(review.file===i));
    b.classList.toggle('viewed',seen.has(i));
    const k=b.firstElementChild;
    k.textContent=seen.has(i)?'✓':fileKind(review.files[i]);
  }
}
function markFile(){
  const {viewed,file}=review;
  if(viewed.has(file))viewed.delete(file);else viewed.add(file);
  updateViewed();
}
function bringFileIntoView(){
  const list=$('changedFiles'),b=list.children[review.file];
  if(!b||!list.clientHeight)return;
  if(b.offsetTop<list.scrollTop)list.scrollTop=b.offsetTop;
  else if(b.offsetTop+b.offsetHeight>list.scrollTop+list.clientHeight)list.scrollTop=b.offsetTop+b.offsetHeight-list.clientHeight;
}
function toggleList(on){
  listOpen=on;$('fileList').hidden=!on;
  $('toggleList').setAttribute('aria-expanded',String(on));
  if(on)bringFileIntoView();
}
window.matchMedia('(max-width:930px)').addEventListener('change',e=>{
  if(e.matches&&listOpen)toggleList(false);
});
function goFile(i,last=false,edit=false){
  review.file=(i+review.files.length)%review.files.length;
  if(edit)selectChange(last?currentFile().groups.length-1:0);
  else selectSection(last?currentFile().sections.length-1:0);
  if(innerWidth<=930)toggleList(false);
  drawFile();
}
function stepFile(k){goFile(review.file+k)}
function stepSection(k){
  const next=review.section+k;
  if(next<0||next>=currentFile().sections.length)goFile(review.file+k,k<0);
  else{selectSection(next);moveToChange()}
}
function stepChange(k){
  const advance=k>0&&review.line!==null&&currentFile().groups[review.group].start>review.line;
  const group=advance?review.group:review.group+k;
  if(group<0||group>=currentFile().groups.length)goFile(review.file+k,k<0,true);
  else{selectChange(group);moveToChange()}
}
function pageDiff(k){
  const view=readers[0];
  view.scrollTop+=k*Math.max(24,view.clientHeight-52);
}
// Logical rows are aligned old/new source pairs. Inline replacements have two
// visual rows (additions first); split view has one fixed-height row per pair.
const LINE_HEIGHT=19;
function lineWindow(view,table,file,side,unified){
  const entries=[],anchors=[],sides=[[],[]];
  function put(index,i){
    sides[i][index]=entries.length;anchors[index]??=entries.length;
    entries.push([index,i]);
  }
  for(let n=0;n<file.rows.length;n++){
    const row=file.rows[n];
    if(!unified||!row.changed){put(n,side);continue}
    let end=n;
    while(file.rows[end+1]?.changed&&sectionAt(file,end+1)===row.section)end++;
    for(const i of [1,0])for(let k=n;k<=end;k++)if(file.rows[k].text[i]!==null)put(k,i);
    n=end;
  }
  view.topOf=(index,i)=>((i==null?undefined:sides[i][index])??anchors[index])*LINE_HEIGHT;
  view.atTop=y=>entries[Math.max(0,Math.min(entries.length-1,Math.floor(y/LINE_HEIGHT)))];
  const canvas=el('div','lineWindow');
  table.style.height=entries.length*LINE_HEIGHT+30+'px';
  table.append(canvas);
  let start=-1,stop=-1;
  view.paintWindow=()=>{
    const n=Math.floor(view.scrollTop/LINE_HEIGHT),first=Math.max(0,n-16);
    const last=Math.min(entries.length,n+Math.ceil(view.clientHeight/LINE_HEIGHT)+16);
    if(first===start&&last===stop)return;
    // Keep overlapping DOM rows and their syntax highlighting on small scrolls.
    function range(from,to){
      const fragment=document.createDocumentFragment();
      for(let j=from;j<to;j++){
        const [index,i]=entries[j],line=makeLine(file.rows[index],index,i,unified);
        if(index===view.selectedRow&&view.topOf(index,review.matchSide)===j*LINE_HEIGHT)line.classList.add('current');
        fragment.append(line);
      }
      return fragment;
    }
    if(first>=stop||last<=start)canvas.replaceChildren(range(first,last));
    else{
      for(let j=start;j<first;j++)canvas.firstChild.remove();
      for(let j=stop;j>last;j--)canvas.lastChild.remove();
      if(first<start)canvas.prepend(range(first,start));
      if(last>stop)canvas.append(range(stop,last));
    }
    start=first;stop=last;
    canvas.style.top=start*LINE_HEIGHT+'px';
  };
}
function makeLine(row,index,i,unified){
  const line=el('div','sourceLine '+columns[i]);
  line.dataset.line=index;
  if(row.text[i]===null){line.classList.add('missing');return line}
  if(row.changed)line.classList.add('change');
  const num=el('span','gutter'),code=el('code');
  num.setAttribute('aria-hidden','true');
  if(unified){
    num.append(el('span','',!row.changed||!i?row.numbers[0]??'':''),
      el('span','',!row.changed||i?row.numbers[1]??'':''));
  }else num.textContent=row.numbers[i]??'';
  if(codeFile(currentFile().path)){
    if(row.changed&&!row.ranges)row.ranges=changes(...row.text);
    paint(code,row.text[i],row.ranges?.[i]??[],row.literal[i]);
  }
  else code.textContent=row.text[i];
  line.append(num,code);return line;
}
function drawFile(){
  const f=currentFile(),fresh=f.kind==='A',removed=f.kind==='D',single=fresh||removed||!!f.note,split=splitView&&!single,unified=!split&&!single;
  const lower=$('diffPanes'),heads=$('sideNames');
  lower.replaceChildren();heads.replaceChildren();
  [lower,heads].forEach(e=>e.classList.toggle('paired',split));
  $('fileName').textContent=f.path;$('fileName').title=f.path;
  $('fileName').scrollLeft=$('fileName').scrollWidth;
  $('filePosition').textContent=(review.file+1)+' / '+review.files.length;
  $('sideBySide').setAttribute('aria-pressed',String(splitView));
  $('oneSide').setAttribute('aria-pressed',String(!splitView));
  stats($('fileStats'),f.added,f.removed);
  updateViewed();bringFileIntoView();

  readers=(split?[0,1]:[removed?0:1]).map(i=>{
    const label=f.note?'File change':fresh?'Added file':removed?'Deleted file':unified?'Inline diff':i?'After':'Before';
    const head=el('div','version '+(unified?'':columns[i]),label);
    head.append(el('code','',unified?model.labels.join('  →  '):model.labels[i]));
    heads.append(head);
    const view=el('div','reader '+(unified?'unified':columns[i]));
    view.tabIndex=0;view.setAttribute('aria-label',label+' '+f.path);
    const table=el('div','lines');
    if(fresh)table.classList.add('newFile');
    view.append(table);lower.append(view);
    lineWindow(view,table,f,i,unified);
    view.paintWindow();return view;
  });
  groupOffsets=f.groups.map(g=>readers[0].topOf(g.start));
  for(const v of readers)v.onscroll=()=>{
    if(mode!=='diff'||!readers.includes(v))return;
    v.paintWindow();
    for(const peer of readers)if(peer!==v&&Math.abs(peer.scrollTop-v.scrollTop)>1)peer.scrollTop=v.scrollTop;
    const y=v.scrollTop,here=v.topOf(v.selectedRow,review.matchSide);
    if(here>=y-4&&here<y+v.clientHeight-8)return;
    const next=rowAt(groupOffsets,y+v.clientHeight*.45);
    if(next!==review.group){selectChange(next);showPosition()}
  };
  moveToChange();
}
window.addEventListener('resize',()=>readers.forEach(v=>v.paintWindow()));
function rowAt(lines,y){
  let lo=0,hi=lines.length;
  while(lo<hi){
    const mid=(lo+hi)>>>1;
    if(lines[mid]<=y)lo=mid+1;
    else hi=mid;
  }
  return Math.max(0,lo-1);
}
function showPosition(){
  const f=currentFile(),g=f.groups[review.group];
  $('hunkPosition').textContent='Section '+(review.section+1)+' / '+f.sections.length;
  for(const [id,k] of [['hunkBack',-1],['hunkNext',1]]){
    const name=f.sections[review.section+k]?.[2];
    const next=review.files[(review.file+k+review.files.length)%review.files.length];
    const label=name||base(next.path);
    $(id).title=(k<0?'↑  ':'↓  ')+label;
    $(id).setAttribute('aria-label',(k<0?'Previous section, ':'Next section, ')+label);
  }
  const {first,count}=f.edits[review.section];
  const position=review.line===null?'Edit '+(review.group-first+1)+' / '+count:count+(count===1?' edit':' edits');
  $('fileRange').textContent=f.note||f.sections[review.section][2]+'   ·   '+(f.kind==='D'?'Deleted file':f.kind==='A'?'New file':position);
  if(f.noNewline){
    const [before,after]=f.noNewline;
    $('fileRange').append(' · No final newline '+(before&&after?'on either side':before?'before':'after'));
  }
  for(const v of readers){
    v.querySelector('.current')?.classList.remove('current');
    v.selectedRow=review.line??g.start;
    const selector='[data-line="'+v.selectedRow+'"]';
    const side=review.matchSide;
    const match=side==null?null:v.querySelector(selector+'.'+columns[side]);
    (match??v.querySelector(selector))?.classList.add('current');
  }
}
function moveToChange(){
  showPosition();
  const top=Math.max(0,readers[0].topOf(readers[0].selectedRow)-(review.line===null?3*LINE_HEIGHT:0));
  for(const v of readers){
    v.scrollTop=top;v.scrollLeft=0;v.paintWindow();
    const word=v.querySelector('.current .delta');
    if(review.line===null&&word&&word.offsetLeft>v.clientWidth-50)v.scrollLeft=Math.max(0,word.offsetLeft-v.clientWidth/2);
  }
}
$('toggleList').onclick=()=>toggleList(!listOpen);
$('viewFlag').onclick=markFile;
$('nextUnread').onclick=()=>{
  for(let i=1;i<=review.files.length;i++){
    const id=(review.file+i)%review.files.length;
    if(!review.viewed.has(id)){goFile(id);break}
  }
};
$('fileBack').onclick=()=>stepFile(-1);$('fileNext').onclick=()=>stepFile(1);
$('hunkBack').onclick=()=>stepSection(-1);$('hunkNext').onclick=()=>stepSection(1);
function changeLayout(split){
  if(split===splitView)return;
  const view=readers[0],top=view.scrollTop;
  const [row,side]=view.atTop(top);
  const offset=top-view.topOf(row,side);
  const left=view.scrollLeft;
  splitView=split;
  drawFile();
  const y=readers[0].topOf(row,side)+offset;
  for(const reader of readers){
    reader.scrollTo(left,y);
    reader.paintWindow();
  }
}
$('sideBySide').onclick=()=>changeLayout(true);
$('oneSide').onclick=()=>changeLayout(false);


function switchTo(next,force=false,side=1){
  if(model.proposal&&next!=='map')return;
  stopPulse();
  stopDrag();clearTimeout(clickTimer);
  if(board&&mode==='map')board.scroll=[vp.scrollLeft,vp.scrollTop];
  mode=next;document.body.dataset.mode=mode;
  const map=mode==='map';
  $('map').hidden=!map;$('diff').hidden=map;
  $('mapMode').setAttribute('aria-pressed',String(map));
  $('diffMode').setAttribute('aria-pressed',String(!map));
  $('diffMode').querySelector('.fullCount').textContent=model.diff.length+(model.diff.length===1?' file':' files');
  $('meta').replaceChildren(model.labels[0],svgArrow(),model.labels[1]);
  if(model.proposal)$('meta').textContent=(model.proposal.draft?'Local draft':'Proposal')+' · '+model.labels[0];
  if(map){
    if(!model.proposal&&!sources.size)indexSources();
    visible=model.steps.map((_,i)=>i);
    // A double-click can target a different diff while a body stays open.
    if(expanded)selected=trace=expanded.n;
  }
  const empty=!map&&!model.diff.length;
  $('emptyDiff').hidden=!empty;$('fileArea').hidden=$('fileBar').hidden=empty;
  if(map)drawMap();else if(!empty)openDiff(force,side);
}
function highlightUpdates(prior){
  const old=new Map(Object.values(prior?.refs??{}).map(ref=>[ref.key,ref]));
  model.pending=new Map();
  for(const ref of Object.values(model.refs)){
    if(ref.context)continue;
    const unseen=prior?.pending?.get(ref.key);
    if(unseen)model.pending.set(ref.key,unseen);
    else if(old.get(ref.key)?.stamp!==ref.stamp)
      model.pending.set(ref.key,ref.helper&&!old.has(ref.key)?'savedNew':'savedEdit');
  }
  showMapUpdates();
}
function showMapUpdates(){
  if(!model?.pending?.size)return;
  if(mode==='map'){
    const bounds=vp.getBoundingClientRect();
    for(const [i,button] of board.buttons.entries()){
      const key=info(i).key,pulse=model.pending.get(key);
      if(!pulse)continue;
      const box=button.getBoundingClientRect();
      if(box.bottom<=bounds.top||box.top>=bounds.bottom||box.right<=bounds.left||box.left>=bounds.right)continue;
      button.classList.add(pulse);
      model.pending.delete(key);
    }
  }
  $('mapMode').classList.toggle('hasUpdates',model.pending.size>0);
  $('mapMode').title=model.pending.size?'Jump to the next updated function':'Signature map';
}
vp.addEventListener('scroll',showMapUpdates,{passive:true});
function setMap(view){
  collapseBody();
  blockClick=false;
  trace=board=null;
  buildMap();
  selected=routes[0].focus;
  if(reviews.has(model))reviews.get(model).source=-1;
  switchTo(view,true);
}
$('mapMode').onclick=()=>{
  if(!routes.length)return;
  if(mode!=='map'){switchTo('map');return}
  const next=visible.find(i=>model.pending?.has(info(i).key));
  if(next!==undefined)choose(next,true);
};
$('diffMode').onclick=()=>{if(mode!=='diff')switchTo('diff',!!expanded)};
$('goCode').onclick=()=>switchTo('diff',true);

function findItems(){
  if(mode==='diff')return (review?.files??[]).map(({path},index)=>({index,label:path}));
  return visible.map(index=>{
    const ref=info(index);
    const label=ref.method?ref.owner+'.'+ref.method:ref.versions[1].code;
    const flow=routes[model.sections.findIndex(s=>s.start<=index&&index<s.end)];
    const detail=ref.file+(model.automatic?'':' · '+flow.title);
    return {index,label,detail};
  });
}
function pointToMatch(item){
  const current=$('matches').querySelector('[aria-selected=true]');
  current?.setAttribute('aria-selected','false');
  item.setAttribute('aria-selected','true');
  $('findQuery').setAttribute('aria-activedescendant',item.id);
  item.scrollIntoView({block:'nearest'});
}
// Native Find sees only the virtualized window. Search the complete line pairs.
function textMatches(query,limit){
  const hits=[];
  if(!query)return hits;
  const {rows}=currentFile();
  for(let index=0;index<rows.length;index++){
    const row=rows[index];
    for(const side of [1,0]){
      if(!side&&!row.changed)continue;
      const text=row.text[side];
      if(text===null)continue;
      const at=text.toLowerCase().indexOf(query);
      if(at<0)continue;
      const start=Math.max(0,at-45),end=at+query.length+75;
      const label=(start?'…':'')+text.slice(start,end).trim()+(end<text.length?'…':'');
      const version=row.changed?(side?'After':'Before'):'Unchanged';
      hits.push({index,side,label,detail:version+' · Line '+row.numbers[side]});
      if(hits.length>limit)return hits;
    }
  }
  return hits;
}
function revealMatch(index,side){
  selectSection(sectionAt(currentFile(),index));
  review.line=index;
  review.matchSide=side;
  if(innerWidth<=930)toggleList(false);
  showPosition();
  for(const v of readers){
    v.scrollTop=Math.max(0,v.topOf(index,side)-v.clientHeight*.35);
    v.paintWindow();
  }
  (readers[side]??readers[0]).focus({preventScroll:true});
}
function listMatches(){
  const query=$('findQuery').value.trim().toLowerCase();
  const text=mode==='diff'&&$('findText').checked,limit=40;
  const hits=text?textMatches(query,limit):findItems().filter(v=>(v.label+' '+(v.detail||'')).toLowerCase().includes(query));
  const list=$('matches');
  list.replaceChildren();
  $('findQuery').removeAttribute('aria-activedescendant');
  for(const {index,label,detail,side} of hits.slice(0,limit)){
    const node=el('div','match');
    node.id='match-'+list.childElementCount;
    node.setAttribute('role','option');
    node.setAttribute('aria-selected','false');
    node.append(el('span','',label));
    if(detail)node.append(el('small','',detail));
    node.onclick=()=>{
      $('findDialog').close();
      if(mode==='map')choose(index,true);
      else if(text)revealMatch(index,side);
      else goFile(index);
    };
    list.append(node);
  }
  if(hits.length)pointToMatch(list.firstElementChild);
  $('matchCount').textContent=text&&!query?'Search both versions, including unchanged lines':
    text&&hits.length>limit?'First '+limit+' matches · Type to narrow':hits.length>limit?'First '+limit+' of '+hits.length+' · Type to narrow':
    hits.length===1?'1 match':hits.length?hits.length+' matches':'No matches';
}
function updateFind(){
  const text=mode==='diff'&&$('findText').checked;
  $('findTitle').textContent=text?base(currentFile().path):mode==='diff'?'Find a changed file':'Find a mapped function';
  $('findQuery').placeholder=text?'Search before and after':mode==='diff'?'File name or path':'Function, file or flow';
  listMatches();
  $('findQuery').focus();
}
function openFind(text){
  clearMatches();
  $('findScope').hidden=mode!=='diff'||!review||!!currentFile().note;
  $(text?'findText':'findFiles').checked=true;
  $('findDialog').showModal();
  syncPulse();
  updateFind();
}
$('findScope').onchange=updateFind;
$('findBtn').onclick=()=>openFind(false);
$('findQuery').oninput=listMatches;
$('findQuery').onkeydown=e=>{
  const hit=$('matches').querySelector('[aria-selected=true]');
  if(e.key==='Escape'){e.preventDefault();$('findDialog').close();return}
  if(!hit)return;
  if(e.key==='Enter'){e.preventDefault();hit.click();return}
  if(e.key!=='ArrowDown'&&e.key!=='ArrowUp')return;
  e.preventDefault();
  pointToMatch(e.key==='ArrowDown'?hit.nextElementSibling||$('matches').firstElementChild:
    hit.previousElementSibling||$('matches').lastElementChild);
};
function clearMatches(){
  $('findQuery').value='';
  $('findQuery').removeAttribute('aria-activedescendant');
  $('matches').replaceChildren();
}
// A queued close event from the last search can arrive after a quick reopen.
$('findDialog').onclose=()=>{if(!$('findDialog').open)clearMatches()};
$('aboutBtn').onclick=()=>{
  $('helpTitle').textContent=mode==='diff'?'Full-file diff':'Signature map';
  $('mapHelp').hidden=mode!=='map';
  $('diffHelp').hidden=mode!=='diff';
  $('scope').hidden=!!model.proposal;
  $('scope').textContent=model.labels.join(' → ')+'. Diff includes whole changed text files. Unchanged files contribute only selected functions.';
  $('about').showModal();
  syncPulse();
};
document.addEventListener('keydown',e=>{
  if(!model||e.defaultPrevented||document.querySelector('dialog[open]')||e.altKey)return;
  if(e.ctrlKey||e.metaKey){
    if(!e.shiftKey&&e.key.toLowerCase()==='f'&&mode==='diff'&&review&&!currentFile().note){
      e.preventDefault();
      openFind(true);
    }
    return;
  }
  if(e.key==='/'){e.preventDefault();$('findBtn').click();return}
  if(mode==='map'){
    const k=e.key;
    if(k==='Escape'){clearTrace();return}
    if(!model.proposal&&k==='Enter'&&(e.target===document.body||e.target.closest('#viewport,#mapMode'))){
      e.preventDefault();
      const item=e.target.closest('.plot');
      if(item)selected=Number(item.dataset.index);
      switchTo('diff',true);return;
    }
    if(k==='Home'){e.preventDefault();fitAll();return}
    if(k==='+'||k==='='||k==='-'){e.preventDefault();scaleBy(k==='-'?1/1.2:1.2);return}
    if(!e.shiftKey&&(k==='ArrowUp'||k==='ArrowDown')){
      const down=k==='ArrowDown',targets=visible.filter(i=>!info(i).context),ids=down?targets:targets.slice().reverse();
      if(!ids.length)return;
      const i=trace===null?ids[0]:ids.find(j=>down?j>selected:j<selected)??ids[0];
      e.preventDefault();choose(i,true);return;
    }
    if(['ArrowUp','ArrowDown','ArrowRight','ArrowLeft'].includes(k)){
      e.preventDefault();board.fit=false;
      positionView(board.x-vp.scrollLeft+(k==='ArrowLeft'?65:k==='ArrowRight'?-65:0),
                   board.y-vp.scrollTop+(k==='ArrowUp'?65:k==='ArrowDown'?-65:0));
      showMapUpdates();
    }
  }else if(review){

    const action={arrowup:()=>e.shiftKey?stepChange(-1):stepSection(-1),arrowdown:()=>e.shiftKey?stepChange(1):stepSection(1),
      arrowleft:()=>stepFile(-1),arrowright:()=>stepFile(1),pageup:()=>pageDiff(-1),pagedown:()=>pageDiff(1),
      j:()=>stepChange(1),k:()=>stepChange(-1),'[':()=>stepFile(-1),']':()=>stepFile(1),v:markFile,
      escape:()=>{if(innerWidth<=930&&!$('fileList').hidden)toggleList(false);}}[e.key.toLowerCase()];
    if(action){e.preventDefault();action()}
  }
});
function releaseReview(){
  stopPulse();
  stopDrag();clearTimeout(clickTimer);
  $('mapMode').classList.remove('hasUpdates');
  $('mapMode').title='Signature map';
  if($('coverageDialog').open)$('coverageDialog').close();
  $('coverageQuery').value='';
  $('coverage').textContent='';
  $('lostPath').hidden=true;
  if($('about').open)$('about').close();
  if($('inputDialog').open)$('inputDialog').close();
  if($('copyDialog').open)$('copyDialog').close();
  if($('findDialog').open)$('findDialog').close();
  clearMatches();
  $('copyChanges').hidden=true;
  $('copyChanges').textContent='Copy changes';
  $('copyText').value='';
  $('planFields').replaceChildren();
  $('planText').value='';$('formError').textContent='';
  for(const id of ['nodes','edges','changedFiles','diffPanes','sideNames','traceNote',
                   'scope','fileName','question','activeNode','fileRange','meta'])$(id).replaceChildren();
  sources.clear();reviews.clear();
  fullReview=model=review=trace=expanded=board=null;hiddenViewed.clear();
  selected=0;readers=[];groupOffsets=[];visible=[];routes=[];
  vp.classList.remove('reading');vp.scrollTo(0,0);
  mode='home';document.body.dataset.mode=mode;
}
// Keep positions and digests only, never source text, between dashboard visits.
function captureReview(){
  if(!model||model.proposal)return null;
  const saved={mode,splitView,listOpen,hideTests:$('hideTests').checked,viewed:new Map(hiddenViewed)};
  if(!model.diff.length)return saved;
  const progress=review??reviews.get(model);
  if(progress)for(const i of progress.viewed){
    const f=model.diff[i];
    saved.viewed.set(f.path,f.version);
  }
  if(mode==='diff'){
    const view=readers[0],top=view.scrollTop;
    const [index,rendered]=view.atTop(top);
    const nums=currentFile().rows[index].numbers;
    const side=nums[rendered]?rendered:1-rendered;
    const chosen=currentFile().rows[review.line??currentFile().groups[review.group].start].numbers;
    const selectedSide=chosen[0]?0:1;
    saved.diff={path:currentFile().path,section:review.section,top,side,number:nums[side],
      selectedSide,selectedLine:chosen[selectedSide],
      left:readers.map(v=>v.scrollLeft),offset:top-view.topOf(index,rendered)};
  }else if(board){
    const ref=diffRef(selected),v=ref.versions[1];
    const file=model.diff.find(f=>f.path===v.file);
    const edit=file?.rows.find(row=>{
      const [a,b]=row;
      if(a&&b&&row.length===3)return false;
      const old=ref.versions[0];
      return (b>=v.line&&b<=v.end)||(old&&old.file===v.file&&a>=old.line&&a<=old.end);
    });
    saved.diff={path:v.file,selectedSide:edit&&!edit[1]?0:1,
      selectedLine:edit?(edit[1]||edit[0]):v.line,section:0,fromMap:true};
    saved.map={x:board.x-vp.scrollLeft,y:board.y-vp.scrollTop,zoom:board.zoom,
      selected,expanded:expanded?.n,fontSize:expanded?.fontSize,target:expanded?.target,trace:trace!==null};
    if(model.automatic||model.named){
      const button=board.buttons[selected];
      Object.assign(saved.map,{key:info(selected).key,focusKey:info(model.steps[selected][2]).key,
        fit:board.fit&&!expanded&&!vp.scrollLeft&&!vp.scrollTop,overview:board.overview,
        targetKey:expanded?info(expanded.target).key:null,focus:document.activeElement===button,
        anchorX:button.offsetLeft,anchorY:button.offsetTop});
    }
  }
  return saved;
}
function loadReview(next,saved=null,requestedView=null){
  releaseReview();
  if(next.proposal)Object.assign(next,proposalMap(next.proposal,next.proposal.text));
  fullReview=next;
  const control=$('hideTests');
  control.checked=!!saved?.hideTests&&!next.proposal;
  $('testFilter').hidden=!!next.proposal;
  model=control.checked?withoutTests(next):next;routes=model.routes;
  if(control.checked&&saved)hiddenViewed=new Map([...saved.viewed].filter(([path])=>testPath(path)));
  document.body.dataset.proposal=String(!!model.proposal);
  vp.setAttribute('aria-label',model.proposal?
    'Proposed calls. Select a signature to trace. Up and down select changes. Home fits the map.':
    'Signature map. Up and down select changed signatures. Enter opens the diff.');
  $('afterKey').textContent=model.proposal?'Proposed':'After';
  $('beforeKey').textContent=model.proposal?'Current':'Before';

  $('mapMode').hidden=!routes.length;
  $('mapMode').disabled=!routes.length;
  splitView=saved?.splitView??false;listOpen=saved?.listOpen??true;
  if(saved&&model.diff.length){
    const seen=new Set();
    const index=model.diff.findIndex(f=>f.path===saved.diff?.path);
    model.diff.forEach((f,i)=>{if(saved.viewed.has(f.path)&&saved.viewed.get(f.path)===f.version)seen.add(i)});
    reviews.set(model,{files:model.diff.slice(),file:0,group:0,source:-1,viewed:seen,
      resume:index<0||routes.length&&saved.diff?.fromMap?null:{...saved.diff,index}});
  }
  if(!routes.length){switchTo('diff',true);return}
  const start=model.proposal?'map':requestedView||saved?.mode||'diff';
  setMap(start);
  if(start==='diff')return;
  // A save can insert a group or move a function. Restore by identity.
  if(saved?.map?.key){
    const old=saved.map;
    let index=model.steps.findIndex(([,k,focus])=>model.refs[k].key===old.key&&info(focus).key===old.focusKey);
    if(index<0){
      $('lostPath').hidden=!old.trace;
      index=model.steps.findIndex(([,k])=>model.refs[k].key===old.key);
    }
    if(index<0)saved.map=null;
    else{
      old.selected=index;
      if(old.expanded!==undefined){
        old.expanded=old.selected;
        old.target=model.steps.findIndex(([,k],i)=>model.refs[k].key===old.targetKey&&callPath(i).includes(index));
      }
    }
  }
  if(saved?.map && saved.map.selected<model.steps.length){
    const old=saved.map;
    selected=old.selected;
    if(old.trace)trace=selected;
    const button=board.buttons[selected];
    if(old.focus)button.focus({preventScroll:true});
    if(old.fit){fitAll(old.overview);highlight();return}
    board.zoom=old.zoom;board.fit=false;
    if(old.expanded!==undefined)changeBody(old.expanded,true,false,old);
    else highlight();
    const dx=old.key?(old.anchorX-button.offsetLeft)*board.zoom:0;
    const dy=old.key?(old.anchorY-button.offsetTop)*board.zoom:0;
    positionView(old.x+dx,old.y+dy);
  }
}
$('hideTests').onchange=()=>{
  if(!fullReview)return;
  const saved=captureReview();
  saved.hideTests=$('hideTests').checked;saved.map=null;
  loadReview(fullReview,saved);
};
marks();
const initial=JSON.parse($('snapshot').textContent);
if(initial)loadReview(initial);
