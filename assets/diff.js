'use strict';
// The active diff owns its source. Per-worktree memories contain only positions,
// file paths and version IDs. They are released when the local tab closes.
const Diff=(()=>{
  const height=21,margin=13,compact=matchMedia('(max-width: 900px)');
  const panes=$('diffPanes'),list=$('changedFiles'),rail=$('rail');
  let snapshot=null,files=[],doc=null,layout=null,readers=[],fileIndex=0,selected=0,section=0;
  let viewed=new Map(),positions=new Map(),folders=new Set(),viewedCount=0;
  const foldFiles=$('foldFiles'),fileWindow=fileTreeWindow(list,treeButton);
  let tree=null,visible=null;
  const filterFolders=new Set();
  let matches=[],selectedSide=1,listOpen=true,split=false,grouped=true,resizeFrame=0;
  let search=null,hit=null,sensitive=false,searchTimer,changedRows=[],positionsBeforeSearch=null;
  let nextPref=()=>{},loadPage,revision,pagePosition=null,wrap=false,measureFrame=0;
  // Measurements belong to a single immutable file in the active snapshot.
  // Losing a correction above the viewport moves a restored position by a
  // whole wrapped line. Weak keys release the offsets with the file.
  const measuredWraps=new WeakMap();
  const topOf=n=>layout.tops?layout.tops[n]:n*height;
  const rowAt=y=>Math.min(layout.length-1,Math.max(0,layout.tops?upperBound(layout.tops,y)-1:Math.floor(y/height)));
  const rowHeight=n=>topOf(n+1)-topOf(n);

  // Estimate wraps with the actual font's cell width. Only rendered lines are
  // measured, so tabs, wide glyphs and fallback fonts cannot desync the panes.
  function measureLayout(){
    const prior=layout.width;
    const width=Math.min(...readers.map(v=>v.clientWidth));
    if(prior===width)return;
    layout.width=width;
    if(!wrap)return;
    const cached=measuredWraps.get(doc.file);
    if(cached?.width===width&&cached.split===layout.split){
      panes.classList.add('wrap');
      layout.tops=cached.tops;
      for(const reader of readers)reader.firstChild.style.height=topOf(layout.length)+24+'px';
      return;
    }
    const sample=el('div','sourceLine measure'),gutter=el('span','gutter'),code=el('code');
    gutter.append(el('span'));
    if(!layout.split&&now().kind==='M')gutter.append(el('span'));
    const zeros=el('span','','0'.repeat(100));
    code.append(zeros);sample.append(gutter,code);
    readers[0].append(sample);
    const cell=zeros.getBoundingClientRect().width/100;
    const style=getComputedStyle(code);
    const room=width-gutter.offsetWidth-parseFloat(style.paddingLeft)-parseFloat(style.paddingRight);
    const columns=Math.max(1,Math.floor(room/(cell||8)));
    sample.remove();
    const tops=new Float64Array(layout.length+1);
    for(let n=0;n<layout.length;n++){
      const a=layout.numbers[0][n],b=layout.numbers[1][n];
      const length=Math.max(a?doc.lines[0][a-1].length:0,b?doc.lines[1][b-1].length:0);
      tops[n+1]=tops[n]+height*Math.max(1,Math.ceil(length/columns));
    }
    if(tops[layout.length]>24000000){
      panes.classList.remove('wrap');
      layout.tops=null;
      notify('Showing long lines without wrapping in this large file');
    }else{
      panes.classList.add('wrap');
      layout.tops=tops;
    }
    for(const reader of readers)reader.firstChild.style.height=topOf(layout.length)+24+'px';
  }
  function adjustWrap(){
    measureFrame=0;
    if(!layout?.tops||!readers.length)return;
    const lengths=new Map();
    for(const reader of readers)for(const line of reader.querySelectorAll('.sourceLine:not(.missing)')){
      const n=Number(line.dataset.line);
      lengths.set(n,Math.max(lengths.get(n)||height,line.lastElementChild.offsetHeight));
    }
    let first=layout.length;
    for(const [n,size] of lengths)if(rowHeight(n)!==size)first=Math.min(first,n);
    if(first===layout.length)return;
    const top=readers[0].scrollTop,index=rowAt(top),offset=top-topOf(index);
    const {tops}=layout;
    let previous=tops[first];
    for(let n=first;n<layout.length;n++){
      const old=tops[n+1];
      tops[n+1]=tops[n]+(lengths.get(n)??old-previous);
      previous=old;
    }
    measuredWraps.set(doc.file,{width:layout.width,split:layout.split,tops});
    for(const v of readers){
      v.firstChild.style.height=topOf(layout.length)+24+'px';
      for(const line of v.querySelectorAll('.sourceLine'))line.style.height=rowHeight(Number(line.dataset.line))+'px';
      v.scrollTop=topOf(index)+Math.min(offset,rowHeight(index)-1);
      v.paintWindow();
    }
    drawRail();
  }
  function changeWrap(){
    if(!layout)return;
    remember();
    wrap=!wrap;
    nextPref('wrap',wrap?'on':'off');
    drawFile('resume');
  }
  const now=()=>files[fileIndex];

  function coordinate(row,prefer=1){
    const side=layout.numbers[prefer][row]?prefer:1-prefer;
    return {side,line:layout.numbers[side][row],before:layout.numbers[0][row]};
  }
  function locate(anchor,same){
    if(!anchor)return 0;
    if(!same&&anchor.before&&layout.offsets[0][anchor.before]!=null)return layout.offsets[0][anchor.before];
    return layout.offsets[anchor.side][anchor.line]??layout.length-1;
  }
  function remember(){
    if(!now())return;
    if(pagePosition){
      positions.set(now().path,{version:now().version,page:pagePosition()});
      return;
    }
    if(!layout||!readers.length)return;
    const top=readers[0].scrollTop;
    const row=rowAt(top);
    positions.set(now().path,{version:now().version,top:coordinate(row),offset:top-topOf(row),
      selected:coordinate(selected,selectedSide),left:readers.map(v=>v.scrollLeft)});
  }
  function memory(){
    remember();
    return {path:now()?.path,viewed,positions,folders,listOpen,hideTests:$('hideTests').checked,grouped,
      query:$('fileQuery').value,filterFolders:new Set(filterFolders),scroll:list.scrollTop};
  }
  function reset(){
    clearTimeout(searchTimer);
    cancelAnimationFrame(resizeFrame);
    cancelAnimationFrame(measureFrame);measureFrame=0;
    if($('jumpDialog').open)$('jumpDialog').close();
    $('jumpList').replaceChildren();
    $('findQuery').value=$('fileQuery').value='';
    $('findBar').hidden=true;
    fileWindow.reset();
    tree=visible=null;
    foldFiles.onclick=null;
    panes.replaceChildren();
    $('sideNames').replaceChildren();
    for(const id of ['fileName','fileRange','ending','meta'])$(id).replaceChildren();
    $('fileName').title='';
    snapshot=doc=layout=search=hit=positionsBeforeSearch=pagePosition=null;
    files=[];readers=[];changedRows=[];matches=[];filterFolders.clear();
    viewed=new Map();positions=new Map();folders=new Set();
    $('diff').hidden=true;
  }

  function orderFiles(){
    const samePaths=refreshFileTree(tree,files,grouped);
    if(!samePaths)tree=buildFileTree(files,grouped);
    files=tree.files;
    viewedCount=0;
    let added=0,removed=0;
    for(const f of files){
      if(viewed.has(f.path))viewedCount++;
      added+=f.added;
      removed+=f.removed;
    }
    stats($('overallStats'),added,removed);
    return samePaths;
  }
  function load(next,saved){
    const first=!snapshot;
    const path=now()?.path??saved?.path,old=now();
    if(first){
      viewed=saved?.viewed??new Map();
      positions=saved?.positions??new Map();
      folders=saved?.folders??new Set();
      listOpen=saved?.listOpen??!compact.matches;
      grouped=saved?.grouped??true;
      $('hideTests').checked=saved?.hideTests??false;
      $('fileQuery').value=saved?.query||'';
      for(const path of saved?.filterFolders||[])filterFolders.add(path);
    }else remember();
    const merged=mergeDiff(next,snapshot);
    if(viewed.size||positions.size){
      const byPath=new Map(merged.diff.map(f=>[f.path,f.version]));
      for(const [name,version] of viewed)if(byPath.get(name)!==version)viewed.delete(name);
      for(const name of positions.keys())if(!byPath.has(name))positions.delete(name);
    }
    snapshot=merged;
    files=$('hideTests').checked?snapshot.diff.filter(f=>!testPath(f.path)):snapshot.diff;
    const samePaths=orderFiles();
    const found=files.findIndex(f=>f.path===path);
    fileIndex=found>=0?found:Math.max(0,Math.min(files.length-1,first?0:fileIndex));
    setMode('diff');
    $('emptyDiff').hidden=!!files.length;
    for(const id of ['fileBar','sheet','sideNames','diffStatus'])$(id).hidden=!files.length;
    $('toggleList').disabled=!files.length;
    $('fileQuery').disabled=!files.length;
    $('hideTests').parentElement.title='Hide common test files and folders';
    toggleList(listOpen,false);
    const restoreScroll=first&&found>=0&&saved?.scroll!=null;
    drawFiles(restoreScroll?saved.scroll:list.scrollTop,samePaths);
    if(!restoreScroll&&(first||old?.path!==now()?.path))ensureFile(false);
    if(!files.length){
      closeSearch();
      panes.replaceChildren();
      readers=[];doc=layout=pagePosition=null;
      $('meta').textContent='No visible changes';
      $('hunkPosition').parentElement.hidden=true;
      return;
    }
    if(!first&&old===now()){
      $('sideNames').hidden=!layout?.split;
      updatePosition();updateMeta();updateViewed();
      return;
    }
    if(old?.path!==now().path)closeSearch();
    drawFile('resume');
  }

  function fileButton(f,index){
    const button=el('button','fileItem');
    button.type='button';
    button.setAttribute('aria-label',f.path);
    button.title=f.path;
    button.dataset.kind=f.kind;
    const glyph=el('span','statusGlyph',f.kind);
    glyph.title=({M:'Modified',A:'Added',D:'Deleted',T:'Type changed'})[f.kind]||'Changed';
    const name=el('span','baseName',basename(f.path));
    if(f.blocked)name.append(el('small','fileDir','  Blocked'));
    else if(f.target)name.append(el('small','fileDir','  Staged'));
    if(!grouped&&directory(f.path))name.append(el('small','fileDir','  '+directory(f.path)));
    const num=el('span','numstat');
    stats(num,f.added,f.removed);
    button.append(glyph,name,num);
    button.onclick=()=>{
      goFile(index,'resume');
      (readers[0]||$('fileName')).focus({preventScroll:true});
    };
    return button;
  }
  function visibleAncestor(path){
    for(let dir=directory(path);dir;dir=directory(dir)){
      if(visible.folderRows.has(dir))return visible.folderRows.get(dir);
    }
  }
  function currentRow(){
    const path=now()?.path||'';
    return visible.fileRows.get(path)||visibleAncestor(path);
  }
  function folderButton(row,collapsed){
    const {node,closed,count}=row;
    const button=el('button','folder');
    button.type='button';
    button.dataset.path=node.path;
    button.title=node.path+'\nAlt+click to '+(closed?'expand':'collapse')+' all children';
    button.setAttribute('aria-label',node.path);
    button.setAttribute('aria-expanded',String(!closed));
    const badge=el('span','folderCount',count);
    badge.title=count+(count===1?' changed file':' changed files');
    button.setAttribute('aria-description',badge.title);
    button.append(icon(closed?'right':'down'),icon(closed?'folder':'folderOpen'),
                  el('span','folderName',node.name),badge);
    button.onclick=e=>{
      if(closed)collapsed.delete(node.path);else collapsed.add(node.path);
      if(e.altKey){
        for(const dir of tree.folders.keys())if(dir.startsWith(node.path+'/')){
          if(closed)collapsed.delete(dir);else collapsed.add(dir);
        }
      }
      drawFiles();
      fileWindow.reveal(visible.folderRows.get(node.path),true);
    };
    return button;
  }
  function paintTreeButton(row,button){
    const {node}=row;
    if(!node.file){
      button.classList.toggle('onPath',!!now()?.path.startsWith(node.path+'/'));
      return;
    }
    const read=viewed.has(node.path);
    button.setAttribute('aria-current',String(node.start===fileIndex));
    const {added,removed,blocked,target}=node.file;
    button.setAttribute('aria-description',[button.firstElementChild.title,blocked?'Blocked':target?'Staged':'',
      added+' additions',removed+' deletions',read?'Viewed':''].filter(Boolean).join(', '));
    button.classList.toggle('viewed',read);
    text(button.firstElementChild,read?'✓':node.file.kind);
  }
  function treeButton(row){
    const {node}=row;
    const button=node.file?fileButton(node.file,node.start):folderButton(row,visible.collapsed);
    paintTreeButton(row,button);
    return button;
  }
  function drawFiles(y=list.scrollTop,samePaths=false){
    const focused=list.contains(document.activeElement)?fileWindow.cursor?.node:null;
    const query=$('fileQuery').value.trim().toLowerCase(),collapsed=query?filterFolders:folders;
    if(!samePaths||visible?.query!==query)visible=visibleFileTree(tree,query,collapsed);
    matches=visible.matches;
    list.style.setProperty('--tree-levels',Math.max(1,visible.depth));
    foldFiles.hidden=!visible.folders.length;
    foldFiles.title=visible.expanded?'Collapse all folders':'Expand all folders';
    foldFiles.setAttribute('aria-label',foldFiles.title);
    setIcon(foldFiles.firstElementChild,visible.expanded?'collapse':'expand');
    foldFiles.onclick=()=>{
      const collapse=visible.expanded;
      for(const path of visible.folders){
        if(collapse)collapsed.add(path);else collapsed.delete(path);
      }
      drawFiles(0);
      if(!collapse)fileWindow.reveal(currentRow());
    };
    const prior=focused&&(focused.file?visible.fileRows:visible.folderRows).get(focused.path);
    const cursor=prior||(focused&&visibleAncestor(focused.path))||currentRow()||visible.rows[0];
    list.hidden=!matches.length;
    $('noFiles').hidden=!!matches.length;
    $('clearFiles').hidden=!query;
    text($('noFilesReason'),query?'No matching files':'No visible files');
    fileWindow.reset(visible.rows,cursor,y);
    if(focused){
      if(cursor)fileWindow.reveal(cursor,true);
      else $('fileQuery').focus({preventScroll:true});
    }
    $('groupFiles').setAttribute('aria-pressed',String(grouped));
    $('groupFiles').title=grouped?'Show a flat list':'Group files by folder';
    const total=snapshot.diff.length;
    $('fileCount').textContent=matches.length===total?total:matches.length+' / '+total;
  }
  function updateProgress(){
    const count=viewedCount;
    const seen=!!now()&&viewed.has(now().path);
    $('viewFlag').disabled=!!now()?.blocked;
    $('viewFlag').setAttribute('aria-pressed',String(seen));
    $('viewFlag').title=seen?'Mark unviewed (V)':'Mark viewed (V)';
    text($('viewCount'),count+' of '+files.length+' viewed');
    $('viewProgress').max=Math.max(1,files.length);
    $('viewProgress').value=count;
    $('nextUnread').disabled=count===files.length;
  }
  function updateViewed(){
    updateProgress();
    if(!list.contains(document.activeElement))fileWindow.tabTo(currentRow()||visible.rows[0]);
    for(const [row,button] of fileWindow.buttons)paintTreeButton(row,button);
  }
  function mark(){
    if(!now()||now().blocked)return;
    if(viewed.delete(now().path))viewedCount--;
    else{viewed.set(now().path,now().version);viewedCount++}
    updateProgress();
    const row=visible.fileRows.get(now().path),button=fileWindow.buttons.get(row);
    if(button)paintTreeButton(row,button);
  }
  function ensureFile(reveal=true){
    if(!listOpen||!now())return;
    if(grouped&&reveal){
      const collapsed=$('fileQuery').value.trim()?filterFolders:folders;
      let changed=false;
      for(let dir=directory(now().path);dir;dir=directory(dir)){
        if(collapsed.delete(dir))changed=true;
      }
      if(changed)drawFiles();
    }
    fileWindow.reveal(currentRow());
  }
  $('fileName').onclick=()=>{
    if(!now())return;
    if(!matches.includes(fileIndex)){
      $('fileQuery').value='';
      drawFiles();
    }
    toggleList(true);
    fileWindow.reveal(currentRow(),true);
  };
  function toggleList(on,reveal=true){
    listOpen=on;
    on=on&&!!files.length;
    const inside=$('fileList').contains(document.activeElement);
    $('fileList').hidden=$('resizeFiles').hidden=!on;
    $('toggleList').setAttribute('aria-expanded',String(on));
    if(!reveal)return;
    if(!on){
      if(inside)$('toggleList').focus({preventScroll:true});
      return;
    }
    ensureFile();
    if(compact.matches)fileWindow.reveal(currentRow()||visible.rows[0],true);
  }
  function goFile(index,position){
    if(!files.length)return;
    remember();
    closeSearch();
    fileIndex=(index+files.length)%files.length;
    if($('fileQuery').value&&!matches.includes(fileIndex)){
      $('fileQuery').value='';drawFiles();
    }
    if(compact.matches)toggleList(false);
    drawFile(position);
    ensureFile();
  }
  function stepFile(delta,position='resume'){
    if(!$('fileQuery').value.trim()||!matches.length)return goFile(fileIndex+delta,position);
    const next=delta>0?upperBound(matches,fileIndex):upperBound(matches,fileIndex-1)-1;
    goFile(matches[(next+matches.length)%matches.length],position);
  }
  function stepChange(delta){
    if(!layout)return;
    const next=section+delta;
    if(next<0||next>=layout.sections.length)stepFile(delta,delta<0?'last':'first');
    else goChange(next);
  }
  function goChange(index){
    if(!layout)return;
    section=index;
    const h=layout.sections[index];
    select(h.start,h.minus?0:1);
    position(h.start,Math.min(6*height,readers[0].clientHeight*.22));
    for(const v of readers){
      const token=v.querySelector('.current .delta');
      if(token&&token.offsetLeft>v.clientWidth-32)v.scrollLeft=Math.max(0,token.offsetLeft-v.clientWidth*.5);
    }
  }
  function select(row,side){
    selected=row;
    selectedSide=side;
    const idx=upperBound(changedRows,row)-1;
    section=Math.max(0,idx);
    updatePosition();
  }
  function updatePosition(){
    const f=now();
    if(!f)return;
    text($('filePosition'),(fileIndex+1)+' / '+files.length+' files');
    $('hunkPosition').parentElement.hidden=!layout;
    $('fileRange').disabled=!layout;
    if(!layout){
      text($('fileRange'),f.note||'No text changes');
      return;
    }
    const line=coordinate(selected,selectedSide);
    const count=layout.sections.length;
    text($('hunkPosition'),(section+1)+' / '+count+' '+(count===1?'change':'changes'));
    text($('fileRange'),(line.side?'After':'Before')+' · Ln '+line.line.toLocaleString());
    for(const v of readers){
      const previous=v.querySelector('.current');
      if(previous?.dataset.line!==String(selected))previous?.classList.remove('current');
      v.querySelector('[data-line="'+selected+'"]')?.classList.add('current');
    }
    placeThumb();
  }
  function labels(){
    return [snapshot.labels[0],now()?.target||snapshot.labels[1]];
  }
  function revisionLabel(side,tag='span'){
    const node=el(tag),caption=labels()[side];
    node.append(revision?.(side,caption)??caption);
    return node;
  }
  function updateMeta(){
    const meta=$('meta');
    meta.replaceChildren(icon('commit'),revisionLabel(0,'code'),icon('arrow'),revisionLabel(1));
    if(!now())return;
    const badges={M:'Modified',A:'Added',D:'Deleted',T:'Type changed'};
    const badge=el('span','fileKind',badges[now().kind]||'Changed');
    badge.dataset.kind=now().kind;
    meta.append(badge);
    if(now().mode)meta.append(el('code','',now().mode));
    const [old,newer]=now().noNewline||[];
    text($('ending'),old||newer?'No final newline '+(old&&newer?'on both sides':old?'before':'after'):'');
  }
  function fileHeader(){
    const f=now();
    const name=$('fileName'),dir=directory(f.path);
    text($('reviewHeading'),'Changes to '+f.path);
    name.title=f.path+'\nReveal current file in the sidebar';
    name.setAttribute('aria-label','Reveal '+f.path+' in changed files');
    name.replaceChildren();
    if(dir)name.append(el('span','pathDir',dir+'/'));
    name.append(basename(f.path));
    name.scrollLeft=name.scrollWidth;
    stats($('fileStats'),f.added,f.removed);
    updateMeta();
    updateViewed();
    const single=!!f.note||f.kind==='A'||f.kind==='D';
    $('sideBySide').disabled=single;
    $('oneSide').disabled=single;
    $('sideBySide').setAttribute('aria-pressed',String(split&&!single));
    $('oneSide').setAttribute('aria-pressed',String(!split||single));
    $('findBtn').disabled=$('wrapLines').disabled=!!f.note;
    $('wrapLines').setAttribute('aria-pressed',String(wrap));
  }
  function drawFile(positionMode){
    const f=now();
    fileHeader();
    if(doc?.file!==f)doc=prepareDocument(f);
    panes.replaceChildren();
    $('sideNames').replaceChildren();
    readers=[];layout=pagePosition=null;changedRows=[];selected=section=0;
    const saved=positionMode==='resume'&&positions.get(f.path);
    rail.hidden=!!doc.note;
    $('railTip').hidden=true;
    const paired=split&&f.kind==='M'&&!doc.note;
    panes.classList.toggle('paired',paired);
    panes.classList.toggle('wrap',wrap);
    $('sideNames').hidden=!paired;
    if(doc.note){
      closeSearch();
      if(f.view){
        const page=saved?.version===f.version?saved.page:null;
        pagePosition=pagedFile(panes,f,loadPage,labels(),page);
        updatePosition();
        return;
      }
      const note=el('div','nothing');
      note.append(icon('file'),el('h2','',doc.note),el('p','',f.path));
      if(f.gitlink)note.append(el('code','',f.gitlink[0]),icon('arrow'),el('code','',f.gitlink[1]));
      panes.append(note);
      updatePosition();
      return;
    }
    layout=layoutDocument(doc,paired);
    changedRows=layout.sections.map(h=>h.start);
    doc.language=syntaxOf(f.path);
    const sides=paired?[0,1]:[f.kind==='D'?0:1];
    for(const side of sides){
      if(paired){
        const label=el('div',side?'after':'before');
        label.append(el('b','',side?'After':'Before'),revisionLabel(side));
        $('sideNames').append(label);
      }
      readers.push(createReader(side));
    }
    measureLayout();
    if(saved?.selected){
      const same=saved.version===f.version;
      select(locate(saved.selected,same),saved.selected.side);
      const target=locate(saved.top,same);
      position(target,-Math.min(saved.offset,rowHeight(target)-1),saved.left);
    }else goChange(positionMode==='last'?layout.sections.length-1:0);
    if(!$('findBar').hidden)updateSearch(false);
    drawRail();
  }

  function changeLayout(value){
    if(value===split||!layout)return;
    remember();split=value;
    nextPref('layout',split?'split':'inline');
    drawFile('resume');
  }
  function position(row,context,scrolls=[]){
    for(let i=0;i<readers.length;i++){
      const reader=readers[i];
      reader.scrollTop=Math.max(0,topOf(row)-context);
      reader.paintWindow();
      reader.scrollLeft=scrolls[i]??scrolls[0]??0;
    }
    placeThumb();
  }
  function createReader(side){
    const v=el('div','reader '+(layout.split?(side?'after':'before'):'unified'));
    v.setAttribute('aria-label',(layout.split?(side?'After':'Before'):'Inline diff')+' '+now().path);
    v.tabIndex=0;
    const lines=el('div','lines'),windowEl=el('div','lineWindow');
    lines.style.height=layout.length*height+24+'px';
    lines.append(windowEl);v.append(lines);panes.append(v);
    let start=-1,stop=-1;
    function chunk(from,to){
      const result=document.createDocumentFragment();
      for(let n=from;n<to;n++)result.append(makeLine(n,side));
      return result;
    }
    v.paintWindow=(force=false)=>{
      const top=rowAt(v.scrollTop);
      const first=Math.max(0,top-margin);
      const last=Math.min(layout.length,rowAt(v.scrollTop+v.clientHeight)+margin+2);
      windowEl.style.top=topOf(first)+'px';
      if(!force&&first===start&&last===stop)return;
      if(force||first>=stop||last<=start)windowEl.replaceChildren(chunk(first,last));
      else{
        for(let n=start;n<first;n++)windowEl.firstChild.remove();
        for(let n=stop;n>last;n--)windowEl.lastChild.remove();
        if(first<start)windowEl.prepend(chunk(first,start));
        if(last>stop)windowEl.append(chunk(stop,last));
      }
      start=first;stop=last;
      if(layout.tops&&!measureFrame)measureFrame=requestAnimationFrame(adjustWrap);
    };
    v.onscroll=()=>{
      if(!layout||!readers.includes(v))return;
      v.paintWindow();
      for(const peer of readers)if(peer!==v&&Math.abs(peer.scrollTop-v.scrollTop)>1){
        peer.scrollTop=v.scrollTop;peer.paintWindow();
      }
      const y=v.scrollTop;
      if(topOf(selected+1)<y||topOf(selected)>y+v.clientHeight){
        const middle=rowAt(y+v.clientHeight*.4);
        const index=Math.max(0,upperBound(changedRows,middle)-1);
        if(index!==section)select(changedRows[index],layout.sections[index].minus?0:1);
      }
      placeThumb();
    };
    return v;
  }
  function makeLine(n,column){
    const left=layout.numbers[0][n],right=layout.numbers[1][n];
    const side=layout.split?column:right?1:0;
    const number=side?right:left;
    const change=layout.changed[n];
    const line=el('div','sourceLine '+(side?'after':'before')+(change?' change':'')+(selected===n?' current':''));
    line.dataset.line=n;
    if(layout.tops)line.style.height=rowHeight(n)+'px';
    if(!number){
      line.classList.add('missing');line.setAttribute('aria-hidden','true');
      return line;
    }
    const gutter=el('span','gutter');
    gutter.setAttribute('aria-hidden','true');
    if(!layout.split&&now().kind==='M')gutter.append(el('span','',left||''),el('span','',right||''));
    else gutter.append(el('span','',number));
    gutter.append(el('b','',change?(side?'+':'−'):''));
    const code=el('code');
    const target=hit?.row===n&&(hit.side===side||!change)?hit.start:-1;
    renderCode(code,doc.lines[side][number-1],doc.language,
      change?wordRanges(doc,side,number):[],search?.regex,target);
    if(change&&doc.crlf){
      const cr=doc.crlf[side].has(number);
      const final=doc.file.noNewline?.[side]&&number===doc.lines[side].length;
      const ending=final?(cr?'CR':'No newline'):cr?'CRLF':'LF';
      code.append(el('span','lineEnding',ending));
    }
    line.append(gutter,code);
    return line;
  }

  // The overview is one small canvas even for a file with thousands of hunks.
  function placeThumb(){
    if(!layout||!readers.length)return;
    const v=readers[0],thumb=$('windowThumb'),h=rail.clientHeight;
    const size=Math.min(h,Math.max(14,h*v.clientHeight/Math.max(1,v.scrollHeight)));
    thumb.style.height=size+'px';
    thumb.style.transform='translateY('+Math.max(0,(h-size)*v.scrollTop/Math.max(1,v.scrollHeight-v.clientHeight))+'px)';
  }
  function drawRail(){
    if(!layout||rail.hidden||!rail.clientHeight)return;
    const c=rail.firstElementChild,w=rail.clientWidth,h=rail.clientHeight;
    const ratio=Math.min(2,devicePixelRatio||1);
    c.width=Math.round(w*ratio);c.height=Math.round(h*ratio);
    const ctx=c.getContext('2d'),palette=getComputedStyle(document.documentElement);
    ctx.scale(ratio,ratio);
    const line=palette.getPropertyValue('--plus'),gone=palette.getPropertyValue('--minus');
    const count=topOf(layout.length);
    for(const block of layout.sections){
      const y=Math.min(h-3,h*topOf(block.start)/count);
      const size=Math.max(3,h*(topOf(block.end+1)-topOf(block.start))/count);
      const half=Math.floor(w/2);
      if(block.minus){
        ctx.fillStyle=gone;ctx.fillRect(2,y,block.plus?half-2:w-4,size);
      }
      if(block.plus){
        ctx.fillStyle=line;ctx.fillRect(block.minus?half:2,y,block.minus?w-half-2:w-4,size);
      }
    }
    if(search){
      ctx.fillStyle=palette.getPropertyValue('--found');
      let last=-1;
      for(const row of search.rows){
        const y=Math.floor(topOf(row>>1)*h/count);
        if(y!==last)ctx.fillRect(0,y,3,2);
        last=y;
      }
    }
    placeThumb();
  }
  function railIndex(event){
    const y=event.clientY-rail.getBoundingClientRect().top;
    const row=rowAt(y/rail.clientHeight*topOf(layout.length));
    const next=upperBound(changedRows,row);
    if(!next)return 0;
    if(next===changedRows.length)return next-1;
    return row-layout.sections[next-1].end<changedRows[next]-row?next-1:next;
  }
  rail.onpointermove=e=>{
    if(!layout)return;
    const block=layout.sections[railIndex(e)],tip=$('railTip');
    const y=e.clientY-rail.getBoundingClientRect().top;
    tip.style.top=Math.max(1,Math.min(rail.clientHeight-31,y-14))+'px';
    text(tip,'Line '+(block.plus?block.b:block.a)+'   +'+block.plus+'  −'+block.minus);
    tip.hidden=false;
  };
  rail.onpointerleave=()=>$('railTip').hidden=true;
  rail.onclick=e=>{if(layout)goChange(railIndex(e))};
  function scrollMatch(){
    select(hit.row,hit.side);
    for(const v of readers){
      v.scrollTop=Math.max(0,topOf(hit.row)-v.clientHeight*.34);
      v.paintWindow(true);
      if(layout.tops)continue;
      const mark=v.querySelector('.activeHit');
      if(mark){
        const box=mark.getBoundingClientRect(),viewport=v.getBoundingClientRect();
        if(box.right>viewport.right-16||box.left<viewport.left+105)
          v.scrollLeft+=box.left-viewport.left-v.clientWidth*.5;
      }
    }
    // The match can be many screens below the start of a wrapped row.
    // Measure the painted window before scrolling past its estimated height.
    if(layout.tops){
      cancelAnimationFrame(measureFrame);
      adjustWrap();
      const reader=readers[layout.split?hit.side:0],mark=reader.querySelector('.activeHit');
      if(mark){
        const box=mark.getBoundingClientRect(),top=reader.getBoundingClientRect().top;
        if(box.top<top||box.bottom>top+reader.clientHeight){
          const target=reader.scrollTop+box.top-top-reader.clientHeight*.34;
          for(const v of readers){
            v.scrollTop=target;
            v.paintWindow();
          }
        }
      }
    }
    placeThumb();
  }
  function matchNumber(index){
    if(!search?.total)return;
    hit=search.occurrence((index+search.total)%search.total);
    text($('matchCount'),(hit.n+1).toLocaleString()+' / '+search.total.toLocaleString());
    scrollMatch();
  }
  function updateSearch(move){
    clearTimeout(searchTimer);searchTimer=null;
    if(!layout||$('findBar').hidden)return;
    const query=$('findQuery').value;
    search=findInDocument(doc,layout,query,sensitive);
    hit=null;
    $('matchBack').disabled=$('matchNext').disabled=!search?.total;
    if(search?.total){
      const row=move?rowAt(positionsBeforeSearch??0):selected;
      const index=search.from(row)%search.total;
      if(move)matchNumber(index);
      else{
        hit=search.occurrence(index);
        text($('matchCount'),(index+1).toLocaleString()+' / '+search.total.toLocaleString());
      }
    }else text($('matchCount'),query?'No matches':'');
    if(!move||!search?.total)readers.forEach(v=>v.paintWindow(true));
    drawRail();
  }
  function openSearch(){
    if(!layout)return;
    if(compact.matches)toggleList(false);
    if($('findBar').hidden){
      positionsBeforeSearch=readers[0].scrollTop;
      $('findBar').hidden=false;
      updateSearch(false);
    }
    $('findQuery').focus();$('findQuery').select();
  }
  function closeSearch(focus=false){
    clearTimeout(searchTimer);
    if($('findBar').hidden)return;
    $('findBar').hidden=true;
    search=hit=positionsBeforeSearch=null;
    if(layout){readers.forEach(v=>v.paintWindow(true));drawRail()}
    if(focus)readers[0]?.focus({preventScroll:true});
  }
  function nextMatch(direction){
    if(searchTimer){updateSearch(true);searchTimer=null;return}
    if(hit)matchNumber(hit.n+direction);
  }
  $('findBtn').onclick=openSearch;
  $('findQuery').oninput=()=>{
    clearTimeout(searchTimer);
    if(layout&&layout.length>20000)
      searchTimer=setTimeout(()=>{searchTimer=null;updateSearch(true)},80);
    else{searchTimer=null;updateSearch(true)}
  };
  $('matchCase').onclick=()=>{
    sensitive=!sensitive;
    $('matchCase').setAttribute('aria-pressed',String(sensitive));
    updateSearch(true);
    $('findQuery').focus();
  };
  $('matchBack').onclick=()=>nextMatch(-1);
  $('matchNext').onclick=()=>nextMatch(1);
  $('closeFind').onclick=()=>closeSearch(true);

  function openJump(){
    if(!layout)return;
    const jumps=$('jumpList');
    jumps.replaceChildren();
    $('jumpNotice').textContent='';
    $('jumpNumber').value='';
    $('jumpSide').value=doc.lines[1].length?'1':'0';
    for(const option of $('jumpSide').options)option.disabled=!doc.lines[Number(option.value)].length;
    let count=0;
    function more(){
      const from=count;
      jumps.querySelector('.more')?.remove();
      for(let n=from;n<Math.min(from+100,layout.sections.length);n++){
        const h=layout.sections[n];
        const line=h.plus?h.b:h.a;
        const snippet=doc.lines[h.plus?1:0][line-1];
        const b=el('button','jumpItem');
        b.setAttribute('aria-current',String(n===section));
        const num=el('span','numstat');
        stats(num,h.plus,h.minus);
        b.append(el('span','jumpLine','Ln '+line),el('span','jumpExcerpt',snippet.trim().slice(0,200)||'Blank line'),num);
        b.onclick=()=>{$('jumpDialog').close();goChange(n)};
        jumps.append(b);count++;
      }
      if(count<layout.sections.length){
        const b=el('button','more','Show more changes');
        b.onclick=more;jumps.append(b);
      }
    }
    more();
    $('jumpDialog').showModal();
    $('jumpNumber').focus();
    jumps.querySelector('[aria-current=true]')?.scrollIntoView({block:'nearest'});
  }
  function jumpLine(){
    const side=Number($('jumpSide').value),number=Number($('jumpNumber').value);
    const max=doc.lines[side].length;
    if(!Number.isInteger(number)||number<1||number>max){
      text($('jumpNotice'),'Enter a line from 1 to '+max.toLocaleString()+'.');
      $('jumpNumber').focus();return;
    }
    $('jumpDialog').close();
    const row=layout.offsets[side][number];
    select(row,side);position(row,readers[0].clientHeight*.33);
  }
  $('hunkPosition').onclick=openJump;
  $('fileRange').onclick=openJump;
  $('jumpGo').onclick=jumpLine;
  $('jumpNumber').onkeydown=e=>{if(e.key==='Enter'){e.preventDefault();jumpLine()}};
  $('jumpDialog').onclose=()=>{if(!$('jumpDialog').open)$('jumpList').replaceChildren()};

  $('clearFiles').onclick=()=>{$('fileQuery').value='';drawFiles(0);$('fileQuery').focus()};
  $('fileQuery').oninput=()=>{filterFolders.clear();drawFiles(0)};
  $('fileQuery').onkeydown=e=>{
    if(e.key==='Escape'){
      e.preventDefault();
      if(!e.currentTarget.value&&compact.matches){toggleList(false);return}
      e.currentTarget.value='';
      drawFiles(0);
      if(compact.matches)fileWindow.reveal(currentRow(),true);
      else readers[0]?.focus({preventScroll:true});
    }else if(e.key==='Enter'){
      e.preventDefault();
      if(matches.length)goFile(matches[0],'resume');
      readers[0]?.focus({preventScroll:true});
    }else if(e.key==='ArrowDown'){
      e.preventDefault();
      const first=visible.rows.find(row=>row.node.file)||visible.rows[0];
      fileWindow.reveal(first,true);
    }
  };
  list.onkeydown=e=>{
    const row=e.target;
    if(!row.matches('[role=treeitem]')||e.altKey||e.ctrlKey||e.metaKey)return;
    if(e.shiftKey&&!$('graph').hidden&&!$('graphScroll').hidden&&['ArrowUp','ArrowDown'].includes(e.key))return;
    const folder=row.classList.contains('folder');
    const open=row.getAttribute('aria-expanded')==='true';
    const {rows}=visible,index=fileWindow.cursor.index;
    let target;
    switch(e.key){
      case 'ArrowDown':target=rows[index+1];break;
      case 'ArrowUp':target=rows[index-1];break;
      case 'PageDown':target=fileWindow.page(1);break;
      case 'PageUp':target=fileWindow.page(-1);break;
      case 'Home':target=rows[0];break;
      case 'End':target=rows.at(-1);break;
      case 'ArrowLeft':
        if(folder&&open)row.click();
        else target=visibleAncestor(folder?row.dataset.path:row.title);
        break;
      case 'ArrowRight':
        if(folder&&!open)row.click();
        else if(folder)target=rows[index+1];
        break;
      default:return;
    }
    e.preventDefault();
    fileWindow.reveal(target,true);
  };
  $('groupFiles').onclick=()=>{
    const current=now();
    grouped=!grouped;orderFiles();
    fileIndex=Math.max(0,files.indexOf(current));
    drawFiles();ensureFile(false);updatePosition();
  };
  $('toggleList').onclick=()=>toggleList(!listOpen);
  $('fileContent').addEventListener('focusin',e=>{
    // Tab must never leave the keyboard focus behind the compact overlay.
    if(compact.matches&&listOpen&&e.target.getBoundingClientRect().left<$('fileList').getBoundingClientRect().right){
      toggleList(false);
    }
  });
  $('closeList').onclick=()=>toggleList(false);
  $('viewFlag').onclick=mark;
  $('wrapLines').onclick=changeWrap;
  $('nextUnread').onclick=()=>{
    for(let n=1;n<=files.length;n++){
      const k=(fileIndex+n)%files.length;
      if(!viewed.has(files[k].path)){goFile(k,'resume');return}
    }
  };
  $('fileBack').onclick=()=>stepFile(-1);
  $('fileNext').onclick=()=>stepFile(1);
  $('hunkBack').onclick=()=>stepChange(-1);
  $('hunkNext').onclick=()=>stepChange(1);
  $('sideBySide').onclick=()=>changeLayout(true);
  $('oneSide').onclick=()=>changeLayout(false);
  $('hideTests').onchange=()=>{
    if(!snapshot)return;
    if($('hideTests').checked&&matches.every(i=>testPath(files[i].path)))$('fileQuery').value='';
    load(snapshot);
    ensureFile(false);
  };
  $('showTests').onclick=()=>$('hideTests').click();
  $('copyPath').onclick=async()=>{
    try{
      await navigator.clipboard.writeText(now().path);
      notify('Relative path copied');
    }catch{
      const range=document.createRange();range.selectNodeContents($('fileName'));
      const selection=getSelection();selection.removeAllRanges();selection.addRange(range);
      notify('Path selected · Press Ctrl+C');
    }
  };

  const grip=$('resizeFiles');
  function setWidth(n){
    const size=Math.round(Math.max(196,Math.min(n,innerWidth*.46,520)));
    $('fileArea').style.setProperty('--file-width',size+'px');
    grip.setAttribute('aria-valuenow',size);
  }
  grip.onpointerdown=e=>{
    if(e.button!==0)return;
    grip.setPointerCapture(e.pointerId);
    grip.classList.add('dragging');
  };
  grip.onpointermove=e=>{if(grip.hasPointerCapture(e.pointerId))setWidth(e.clientX)};
  grip.onlostpointercapture=()=>grip.classList.remove('dragging');
  grip.ondblclick=()=>setWidth(294);
  grip.onkeydown=e=>{
    if(!['ArrowLeft','ArrowRight'].includes(e.key))return;
    e.preventDefault();setWidth($('fileList').clientWidth+(e.key==='ArrowLeft'?-20:20));
  };
  compact.addEventListener('change',e=>{if(snapshot)toggleList(!e.matches)});
  new ResizeObserver(()=>{
    cancelAnimationFrame(resizeFrame);
    resizeFrame=requestAnimationFrame(()=>{
      if(!layout)return;
      const y=readers[0].scrollTop,first=rowAt(y),offset=y-topOf(first);
      const width=layout.width;
      measureLayout();
      if(wrap&&width!==layout.width){
        for(const v of readers){
          v.scrollTop=topOf(first)+Math.min(offset,rowHeight(first)-1);
          v.paintWindow(true);
        }
      }else readers.forEach(v=>v.paintWindow());
      drawRail();
    });
  }).observe($('sheet'));
  $('sheet').onpointerdown=()=>{if(compact.matches&&listOpen)toggleList(false)};
  function key(e){
    if(!snapshot||e.defaultPrevented||e.altKey)return;
    const k=e.key.toLowerCase();
    if(e.ctrlKey||e.metaKey){
      if(layout&&(k==='f'||k==='g')){
        e.preventDefault();
        if(k==='f')openSearch();else openJump();
      }
      return;
    }
    if(k==='escape'&&!$('findBar').hidden){e.preventDefault();closeSearch(true);return}
    if(k==='f3'&&!$('findBar').hidden){e.preventDefault();nextMatch(e.shiftKey?-1:1);return}
    if(e.target===$('findQuery')){
      if(k==='enter'){e.preventDefault();nextMatch(e.shiftKey?-1:1)}
      return;
    }
    if(e.target.matches('input,textarea,select')||!files.length)return;
    const action={
      '/':()=>{toggleList(true,false);$('fileQuery').focus();$('fileQuery').select()},
      arrowleft:()=>stepFile(-1),arrowright:()=>stepFile(1),
      arrowup:()=>stepChange(-1),arrowdown:()=>stepChange(1),
      j:()=>stepChange(1),k:()=>stepChange(-1),
      '[':()=>stepFile(-1),']':()=>stepFile(1),v:mark,
      b:()=>toggleList(!listOpen),w:changeWrap,s:()=>{if(!$('sideBySide').disabled)changeLayout(!split)},
      home:()=>position(0,0),end:()=>position(layout.length-1,0),
      pagedown:()=>{readers[0].scrollTop+=readers[0].clientHeight-2*height},
      pageup:()=>{readers[0].scrollTop-=readers[0].clientHeight-2*height}
    }[k];
    if(k==='escape'&&listOpen&&$('fileQuery').value){
      e.preventDefault();$('fileQuery').value='';drawFiles();ensureFile(false);return;
    }
    if(k==='escape'&&listOpen&&compact.matches){e.preventDefault();toggleList(false);return}
    if(action&&(layout||!['home','end','pageup','pagedown'].includes(k))){e.preventDefault();action()}
  }
  function settings(options,save,readPage,renderRevision){
    nextPref=save;
    loadPage=readPage;
    revision=renderRevision;
    split=options.layout==='split';
    wrap=options.wrap==='on';
  }
  return {load,reset,memory,settings,key,drawRail,hasData:()=>!!snapshot};
})();
