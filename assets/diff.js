'use strict';
// The active diff owns its source. Per-worktree memories contain only positions,
// file paths and version IDs. They are released when the local tab closes.
const Diff=(()=>{
  const height=21,margin=13,compact=matchMedia('(max-width: 900px)');
  const panes=$('diffPanes'),list=$('changedFiles'),rail=$('rail');
  const hideTests=$('hideTests'),hideDeleted=$('hideDeleted');
  const deleted=file=>file.kind==='D';
  const included=file=>(!hideDeleted.checked||!deleted(file))&&(!hideTests.checked||!testPath(file.path));
  let snapshot=null,files=[],doc=null,layout=null,readers=[],fileIndex=0,selected=0,section=0;
  let source=null;
  let positions=new Map(),folders=new Set();
  const foldFiles=$('foldFiles'),fileWindow=fileTreeWindow(list,treeButton);
  let tree=null,visible=null;
  const inventory=new Map();
  let additions=0,deletions=0,paged=0,metaStamp=null;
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

  function lineColumns(value,tabSize){
    let columns=0,start=0;
    for(let tab=value.indexOf('\t');tab!==-1;tab=value.indexOf('\t',start)){
      columns+=tab-start;
      columns+=tabSize-columns%tabSize;
      start=tab+1;
    }
    return columns+value.length-start;
  }
  function estimateColumns(tabSize){
    const widths=new Uint32Array(layout.length);
    for(let n=0;n<layout.length;n++){
      const a=layout.numbers[0][n],b=layout.numbers[1][n];
      const before=a?lineColumns(doc.lines[0][a-1],tabSize):0;
      const after=b&&layout.changed[n]?lineColumns(doc.lines[1][b-1],tabSize):0;
      widths[n]=Math.max(before,after);
    }
    return widths;
  }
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
      layout.columns=cached.columns;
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
    const tabSize=Number(style.tabSize)||4;
    sample.remove();
    // Divider drags often move by less than one character. Keep the
    // measured offsets until the number of available cells changes.
    if(layout.columns===columns)return;
    layout.columns=columns;
    layout.widths??=estimateColumns(tabSize);
    const tops=new Float64Array(layout.length+1);
    for(let n=0;n<layout.length;n++){
      tops[n+1]=tops[n]+height*Math.max(1,Math.ceil(layout.widths[n]/columns));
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
    let first=layout.length,last=-1;
    const changes=new Map();
    for(const [n,size] of lengths){
      const delta=size-rowHeight(n);
      if(!delta)continue;
      changes.set(n,delta);
      first=Math.min(first,n);
      last=Math.max(last,n);
      layout.railDelta=(layout.railDelta||0)+Math.abs(delta);
    }
    if(!changes.size)return;
    const top=readers[0].scrollTop,index=rowAt(top),offset=top-topOf(index);
    const {tops}=layout;
    // Only the measured window has different row heights. Everything
    // after it moves by the same amount, often zero.
    let shift=0;
    for(let n=first;n<=last;n++){
      shift+=changes.get(n)||0;
      tops[n+1]+=shift;
    }
    if(shift)for(let i=last+2;i<tops.length;i++)tops[i]+=shift;
    measuredWraps.set(doc.file,{width:layout.width,columns:layout.columns,split:layout.split,tops});
    const target=topOf(index)+Math.min(offset,rowHeight(index)-1);
    for(const v of readers){
      v.firstChild.style.height=topOf(layout.length)+24+'px';
      for(const line of v.querySelectorAll('.sourceLine')){
        const n=Number(line.dataset.line);
        if(changes.has(n))line.style.height=rowHeight(n)+'px';
      }
    }
    for(const v of readers)v.scrollTop=target;
    for(const v of readers)v.paintWindow();
    // The sum of absolute corrections bounds how far any marker can
    // move. Keep the thumb exact without repainting subpixel changes.
    if(layout.railDelta*rail.clientHeight>=topOf(layout.length))drawRail();
    else placeThumb();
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
    positions.set(now().path,{version:doc.file.version,sourcePage:source?.page,top:coordinate(row),offset:top-topOf(row),
      selected:coordinate(selected,selectedSide),left:readers[0].scrollLeft});
  }
  function memory(){
    remember();
    return {path:now()?.path,positions,folders,listOpen,grouped,
      hideTests:hideTests.checked,hideDeleted:hideDeleted.checked,
      query:$('fileQuery').value,filterFolders:new Set(filterFolders),scroll:list.scrollTop};
  }
  function reset(){
    closeFileMenu();
    clearTimeout(searchTimer);
    cancelAnimationFrame(resizeFrame);
    cancelAnimationFrame(measureFrame);measureFrame=0;
    if($('jumpDialog').open)$('jumpDialog').close();
    $('jumpList').replaceChildren();
    $('findQuery').value=$('fileQuery').value='';
    $('findBar').hidden=true;
    fileWindow.reset();
    inventory.clear();
    metaStamp=null;
    tree=visible=null;
    foldFiles.onclick=null;
    panes.replaceChildren();
    $('sideNames').replaceChildren();
    for(const id of ['fileName','fileRange','ending','meta'])$(id).replaceChildren();
    $('fileName').title='';
    snapshot=doc=layout=search=hit=positionsBeforeSearch=pagePosition=null;
    source=null;
    $('sourcePrev').onclick=$('sourceNext').onclick=$('sourcePage').onkeydown=null;
    $('findQuery').placeholder='Find in file';
    $('findBtn').title='Find in this file (Ctrl+F)';
    files=[];readers=[];changedRows=[];matches=[];filterFolders.clear();
    positions=new Map();folders=new Set();
    $('diff').hidden=true;
  }

  const withoutLineTotals=file=>file.view==='encoded'&&!file.added&&!file.removed?1:0;
  function fileTotals(target,added,removed,previews){
    if(!previews)return stats(target,added,removed);
    const key=added+':'+removed+':'+previews;
    if(target.dataset.stat===key)return;
    if(added||removed)stats(target,added,removed);
    else target.replaceChildren();
    const label=el('span','pagedTotal',previews===1?'Paged':previews+' paged');
    label.title='Line counts exclude large files compared by byte offset';
    target.dataset.stat=key;
    target.append(label);
  }

  function orderFiles(){
    const samePaths=refreshFileTree(tree,files,grouped);
    if(!samePaths)tree=buildFileTree(files,grouped);
    files=tree.files;
    additions=deletions=paged=0;
    if(snapshot.browse)return samePaths;
    for(const node of tree.leaves){
      inventory.get(node.path).node=node;
      const f=node.file;
      additions+=f.added;
      deletions+=f.removed;
      paged+=withoutLineTotals(f);
    }
    fileTotals($('overallStats'),additions,deletions,paged);
    return samePaths;
  }
  function applyUpdates(next){
    const changes=fileUpdates(next,snapshot,inventory);
    // A deletion or restoration can change both the filter and its results.
    if(changes.some(({old,file})=>deleted(old)!==deleted(file))){
      const diff=snapshot.diff.slice();
      for(const {slot,file} of changes)diff[slot.index]=file;
      return load({...snapshot,labels:next.labels,diff});
    }
    const current=now();
    const labelsChanged=snapshot.labels.some((label,i)=>label!==next.labels[i]);
    const redraw=labelsChanged||changes.some(change=>change.old===current);
    if(redraw)remember();
    snapshot.labels=next.labels;
    for(const {slot,old,file} of changes){
      snapshot.diff[slot.index]=file;
      // Hidden files are still part of the complete inventory.
      const node=slot.node;
      if(!node)continue;
      node.file=files[node.start]=file;
      additions+=file.added-old.added;
      deletions+=file.removed-old.removed;
      paged+=withoutLineTotals(file)-withoutLineTotals(old);
      const row=visible.fileRows.get(file.path),button=fileWindow.buttons.get(row);
      if(button)paintTreeButton(row,button);
    }
    fileTotals($('overallStats'),additions,deletions,paged);
    if(current&&redraw)drawFile('resume',{partial:true});
  }
  function browse(data,requested,saved,read){
    if(data.files)load({diff:data.files,browse:read,pathPrefix:data.pathPrefix},saved);
    if(!requested||now()?.id!==requested||!('source' in data))return;
    if(!data.source&&source?.note==='File unavailable')return;
    const focused=readers.includes(document.activeElement)||document.activeElement===$('fileName');
    remember();
    // Carry only lexical state from a verified adjacent page, never its source.
    if(data.source?.revision&&data.source.revision===source?.revision&&doc?.language==='sql'&&doc.tokens){
      const states=source.pageStates||new Map();
      if(data.source.page===source.page+1)states.set(data.source.page,doc.tokens[1].end());
      data.source.pageStates=states;
    }
    source=data.source||{id:now().id,path:now().path,note:'File unavailable'};
    drawFile('resume',{partial:true});
    if(focused)readers[0]?.focus({preventScroll:true});
  }
  function load(next,saved){
    if(next.partial)return applyUpdates(next);
    const first=!snapshot;
    const path=now()?.path??saved?.path,old=now();
    if(first){
      fileLabels(!!next.browse);
      positions=saved?.positions??new Map();
      folders=saved?.folders??new Set();
      listOpen=saved?.listOpen??(!!next.browse||!compact.matches);
      grouped=saved?.grouped??true;
      hideTests.checked=saved?.hideTests??false;
      hideDeleted.checked=saved?.hideDeleted??false;
      $('fileQuery').value=saved?.query||'';
      for(const path of saved?.filterFolders||[])filterFolders.add(path);
    }else remember();
    snapshot=next.browse?next:mergeDiff(next,snapshot);
    inventory.clear();
    snapshot.diff.forEach((file,index)=>inventory.set(file.path,{index}));
    for(const name of positions.keys())if(!inventory.has(name))positions.delete(name);
    $('deletedFilter').hidden=!!next.browse||!snapshot.diff.some(deleted);
    files=hideTests.checked||hideDeleted.checked?snapshot.diff.filter(included):snapshot.diff;
    const samePaths=orderFiles();
    const found=files.findIndex(f=>f.path===path);
    fileIndex=found>=0?found:Math.max(0,Math.min(files.length-1,first?0:fileIndex));
    if(first&&next.browse&&found<0){
      const readme=files.findIndex(f=>/^readme(?:\.md|\.rst|\.txt)?$/i.test(f.path));
      if(readme>=0)fileIndex=readme;
    }
    setMode('diff');
    $('emptyDiff').hidden=!!files.length;
    for(const id of ['fileBar','sheet','sideNames','diffStatus'])$(id).hidden=!files.length;
    $('toggleList').disabled=!files.length;
    $('fileQuery').disabled=!files.length;
    toggleList(listOpen,false);
    const restoreScroll=first&&found>=0&&saved?.scroll!=null;
    drawFiles(restoreScroll?saved.scroll:list.scrollTop,samePaths);
    if(!restoreScroll&&(first||old?.path!==now()?.path))ensureFile(false);
    if(!files.length){
      text($('showTests'),!hideDeleted.checked?'Show test files':hideTests.checked?'Show all changed files':'Show deleted files');
      closeSearch();
      panes.replaceChildren();
      readers=[];doc=layout=pagePosition=null;
      metaStamp=null;
      $('meta').textContent='No visible changes';
      $('readerControls').classList.remove('editableRange');
      $('hunkPosition').parentElement.hidden=true;
      return;
    }
    if(!first&&(old===now()||next.browse&&old?.id===now().id)){
      $('sideNames').hidden=!layout?.split;
      updatePosition();updateMeta();updateTreeSelection();
      return;
    }
    if(old?.path!==now().path)closeSearch();
    drawFile('resume');
  }

  function fileButton(f,index){
    const button=el('button','fileItem');
    button.type='button';
    button.setAttribute('aria-label',f.path);
    button.setAttribute('aria-haspopup','menu');
    button.title=f.path;
    button.onclick=()=>{
      goFile(index,'resume');
      (readers[0]||$('fileName')).focus({preventScroll:true});
    };
    return button;
  }
  function fileDetails(button,f){
    button.file=f;
    if(snapshot.browse){
      const name=el('span','baseName',basename(f.path));
      if(!grouped&&directory(f.path))name.append(el('small','fileDir','  '+directory(f.path)));
      button.replaceChildren(icon('file'),name);
      if(f.untracked)button.append(el('span','newFile','New'));
      button.setAttribute('aria-description',f.untracked?'New file':'Tracked file');
      return;
    }
    button.dataset.kind=f.kind;
    const glyph=el('span','statusGlyph',f.kind);
    glyph.title=({M:'Modified',A:'Added',D:'Deleted',T:'Type changed'})[f.kind]||'Changed';
    const name=el('span','baseName',basename(f.path));
    if(f.blocked)name.append(el('small','fileDir','  Blocked'));
    else if(f.target)name.append(el('small','fileDir','  Staged'));
    if(!grouped&&directory(f.path))name.append(el('small','fileDir','  '+directory(f.path)));
    const num=el('span','numstat');
    fileTotals(num,f.added,f.removed,withoutLineTotals(f));
    button.replaceChildren(glyph,name,num);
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
    badge.title=count+(snapshot.browse?'':' changed')+(count===1?' file':' files');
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
    if(button.file!==node.file)fileDetails(button,node.file);
    button.setAttribute('aria-current',String(node.start===fileIndex));
    if(snapshot.browse)return;
    const {added,removed,blocked,target}=node.file;
    button.setAttribute('aria-description',[button.firstElementChild.title,blocked?'Blocked':target?'Staged':'',
      added+' additions',removed+' deletions'].filter(Boolean).join(', '));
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
    const reuse=samePaths&&visible?.query===query;
    if(!reuse)visible=visibleFileTree(tree,query,collapsed);
    matches=visible.matches;
    const total=snapshot.diff.length;
    text($('fileCount'),matches.length===total?String(total):matches.length+' / '+total);
    if(reuse)return;
    closeFileMenu();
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
  }
  function updateTreeSelection(){
    if(!list.contains(document.activeElement))fileWindow.tabTo(currentRow()||visible.rows[0]);
    for(const [row,button] of fileWindow.buttons)paintTreeButton(row,button);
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
    if(snapshot.browse){
      readers[0].scrollTop+=delta*height;
      return;
    }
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
      if(token&&token.offsetLeft>v.clientWidth-32){
        scrollColumns(token.offsetLeft-v.clientWidth*.5);
        break;
      }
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
    const f=source||now();
    if(!f)return;
    text($('filePosition'),(fileIndex+1)+' / '+files.length+(files.length===1?' file':' files'));
    $('hunkPosition').parentElement.hidden=!layout||!!source;
    $('fileRange').disabled=!layout;
    if(!layout){
      text($('fileRange'),f.note||'No text changes');
      return;
    }
    const line=coordinate(selected,selectedSide);
    const count=layout.sections.length;
    if(!source)text($('hunkPosition'),(section+1)+' / '+count+' '+(count===1?'change':'changes'));
    const prefix=source?(source.pages>1?'Page '+(source.page+1)+' · ':''):(line.side?'After':'Before')+' · ';
    text($('fileRange'),prefix+'Ln '+line.line.toLocaleString());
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
    if(source)return sourceMeta(source,snapshot.browse);
    const file=now();
    if(!file)return;
    const [old,newer]=file.noNewline||[];
    text($('ending'),old||newer?'No final newline '+(old&&newer?'on both sides':old?'before':'after'):'');
    // Keep the focused commit button in place across live saves.
    const stamp=JSON.stringify([...labels(),file.kind,file.mode,file.encoding]);
    if(stamp===metaStamp)return;
    metaStamp=stamp;
    const meta=$('meta');
    meta.replaceChildren(icon('commit'),revisionLabel(0,'code'),icon('arrow'),revisionLabel(1));
    $('readerControls').classList.toggle('editableRange',!!meta.querySelector('.storyCommit'));
    const badges={M:'Modified',A:'Added',D:'Deleted',T:'Type changed'};
    const badge=el('span','fileKind',badges[file.kind]||'Changed');
    badge.dataset.kind=file.kind;
    meta.append(badge);
    if(file.mode)meta.append(el('code','',file.mode));
    if(file.encoding)meta.append(el('code','',file.encoding));
  }
  function showPath(path){
    // Keep a scrolled path in place and avoid a forced layout on every save.
    const name=$('fileName');
    if(name.textContent===path)return;
    const dir=directory(path);
    text($('reviewHeading'),(source?'Saved file ':'Changes to ')+path);
    name.title=path+'\nReveal current file in the sidebar';
    name.setAttribute('aria-label','Reveal '+path+(source?' in all files':' in changed files'));
    name.replaceChildren();
    if(dir)name.append(el('span','pathDir',dir+'/'));
    name.append(basename(path));
    name.scrollLeft=name.scrollWidth;
  }
  function fileHeader(){
    const f=source||now();
    showPath(f.path);
    if(!source)fileTotals($('fileStats'),f.added,f.removed,withoutLineTotals(f));
    updateMeta();
    const single=!!source||!!f.note||f.kind==='A'||f.kind==='D';
    $('sideBySide').disabled=single;
    $('oneSide').disabled=single;
    $('sideBySide').setAttribute('aria-pressed',String(split&&!single));
    $('oneSide').setAttribute('aria-pressed',String(!split||single));
    $('findBtn').disabled=$('wrapLines').disabled=!!f.note;
    $('wrapLines').setAttribute('aria-pressed',String(wrap));
  }
  function drawFile(positionMode,{partial=false}={}){
    const item=now();
    if(snapshot.browse&&item.id!==source?.id){
      source={id:item.id,path:item.path,note:'Opening file…'};
      snapshot.browse(item.id,positions.get(item.path)?.sourcePage||0);
    }
    const f=source||item;
    fileHeader();
    // A partial update already repainted the affected rows in applyUpdates.
    // It never changes the selection, folder order or keyboard cursor.
    if(!partial)updateTreeSelection();
    if(doc?.file!==f)doc=prepareDocument(f);
    panes.replaceChildren();
    $('sideNames').replaceChildren();
    readers=[];layout=pagePosition=null;changedRows=[];selected=section=0;
    const saved=positionMode==='resume'&&positions.get(f.path);
    rail.hidden=!!doc.note||!!source;
    $('railTip').hidden=true;
    const paired=split&&f.kind==='M'&&!doc.note;
    panes.classList.toggle('paired',paired);
    $('readerControls').classList.toggle('paired',paired);
    panes.classList.toggle('wrap',wrap);
    $('sideNames').hidden=!paired;
    doc.language=source?.view==='bytes'?'plain':syntaxOf(f.path);
    panes.dataset.language=doc.language;
    if(doc.note){
      closeSearch();
      if(f.view&&!source){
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
    if(doc.language!=='plain'&&structuredSyntax.language(f.path)){
      const initial=source?.pageStates?.get(source.page);
      doc.tokens??=doc.lines.map(lines=>structuredSyntax.reader(doc.language,lines,initial));
    }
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
    if(saved?.selected&&(!source||saved.sourcePage===source.page)){
      const same=saved.version===f.version;
      select(locate(saved.selected,same),saved.selected.side);
      const target=locate(saved.top,same);
      position(target,-Math.min(saved.offset,rowHeight(target)-1),saved.left);
    }else if(source){
      select(0,1);
      position(0,0);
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
  function matchWidths(){
    if(!layout.split||layout.tops)return;
    // Keep the widest rendered line in range when it leaves the virtual
    // window. Either bottom scrollbar can then reach the same column.
    const width=Math.max(readers[0].scrollWidth,readers[1].scrollWidth);
    if(width<=Math.max(layout.width,layout.lineWidth||0))return;
    layout.lineWidth=width;
    for(const v of readers)v.firstChild.style.minWidth=width+'px';
  }
  function scrollColumns(left){
    layout.left=left;
    for(const v of readers)v.scrollLeft=left;
  }
  function position(row,context,left=0){
    const top=Math.max(0,topOf(row)-context);
    for(const reader of readers)reader.scrollTop=top;
    for(const reader of readers)reader.paintWindow();
    matchWidths();
    scrollColumns(left);
    placeThumb();
  }
  function createReader(side){
    const v=el('div','reader '+(layout.split?(side?'after':'before'):'unified'));
    v.setAttribute('aria-label',(source?'Saved file':layout.split?(side?'After':'Before'):'Inline diff')+' '+now().path);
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
    let paintedY=-1;
    v.paintWindow=(force=false,y=v.scrollTop,viewport=v.clientHeight)=>{
      paintedY=y;
      const top=rowAt(y);
      const first=Math.max(0,top-margin);
      const last=Math.min(layout.length,rowAt(y+viewport)+margin+2);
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
    v.repaintLine=n=>{
      if(n>=start&&n<stop)windowEl.children[n-start].replaceWith(makeLine(n,side));
    };
    v.onscroll=()=>{
      if(!layout||!readers.includes(v))return;
      const x=v.scrollLeft;
      if(layout.split&&!layout.tops&&x!==layout.left){
        // A mirrored event must not undo a newer drag in the other pane.
        layout.left=x;
        readers[1-side].scrollLeft=x;
      }
      const y=v.scrollTop;
      const viewport=v.clientHeight;
      const moved=y!==paintedY;
      if(moved){
        // Read geometry before either pane changes its rows. The mirrored
        // scroll event has already been painted when it arrives.
        for(const peer of readers)if(peer!==v&&Math.abs(peer.scrollTop-y)>1)peer.scrollTop=y;
        for(const reader of readers)reader.paintWindow(false,y,viewport);
        matchWidths();
      }
      if(topOf(selected+1)<y||topOf(selected)>y+viewport){
        const middle=rowAt(y+viewport*.4);
        if(source)return select(middle,1);
        const index=Math.max(0,upperBound(changedRows,middle)-1);
        if(index!==section)return select(changedRows[index],layout.sections[index].minus?0:1);
      }
      if(moved)placeThumb();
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
    const readTokens=doc.tokens?()=>doc.tokens[side](number-1):null;
    renderCode(code,doc.lines[side][number-1],doc.language,
      change?wordRanges(doc,side,number):[],search?.regex,target,readTokens);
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
    if(!layout||!readers.length||rail.hidden)return;
    const v=readers[0],thumb=$('windowThumb'),h=rail.clientHeight;
    const viewport=v.clientHeight,total=v.scrollHeight,y=v.scrollTop;
    const size=Math.min(h,Math.max(14,h*viewport/Math.max(1,total)));
    rail.classList.toggle('scrollable',size<h);
    thumb.style.height=size+'px';
    thumb.style.transform='translateY('+Math.max(0,(h-size)*y/Math.max(1,total-viewport))+'px)';
  }
  function drawRail(){
    if(!layout||rail.hidden||!rail.clientHeight)return;
    layout.railDelta=0;
    const c=rail.firstElementChild,w=rail.clientWidth,h=rail.clientHeight;
    const ratio=Math.min(2,devicePixelRatio||1);
    layout.railHeight=h;
    layout.railWidth=w;
    layout.ratio=ratio;
    c.width=Math.round(w*ratio);c.height=Math.round(h*ratio);
    const ctx=c.getContext('2d'),palette=getComputedStyle(document.documentElement);
    ctx.scale(ratio,ratio);
    const line=palette.getPropertyValue('--plus'),gone=palette.getPropertyValue('--minus');
    const count=topOf(layout.length);
    // Thousands of changes may occupy the same canvas pixels. Combine
    // overlapping markers of the same kind before sending them to canvas.
    const half=Math.floor(w/2);
    let start=0,end=0,minus=false,plus=false;
    function stroke(){
      if(minus){
        ctx.fillStyle=gone;ctx.fillRect(2,start,plus?half-2:w-4,end-start);
      }
      if(plus){
        ctx.fillStyle=line;ctx.fillRect(minus?half:2,start,minus?w-half-2:w-4,end-start);
      }
    }
    for(const block of layout.sections){
      const top=topOf(block.start),y=Math.min(h-3,h*top/count);
      const size=Math.max(3,h*(topOf(block.end+1)-top)/count);
      if(y>end||minus!==!!block.minus||plus!==!!block.plus){
        stroke();
        start=end=y;
        minus=!!block.minus;plus=!!block.plus;
      }
      end=Math.max(end,y+size);
    }
    stroke();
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
  let railDrag=null;
  rail.onpointerdown=e=>{
    if(!layout||rail.hidden||!e.isPrimary||e.button!==0||railDrag)return;
    const thumb=$('windowThumb').getBoundingClientRect();
    const grab=e.clientY>=thumb.top&&e.clientY<=thumb.bottom?(e.clientY-thumb.top)/thumb.height:.5;
    railDrag={id:e.pointerId,path:now().path,start:e.clientY,grab,moved:false};
    rail.setPointerCapture(e.pointerId);
    $('railTip').hidden=true;
  };
  rail.onpointermove=e=>{
    if(!layout||rail.hidden)return;
    if(railDrag){
      if(railDrag.id!==e.pointerId||railDrag.path!==now().path)return;
      // Allow a little movement when clicking a change marker.
      if(!railDrag.moved&&Math.abs(e.clientY-railDrag.start)<3)return;
      railDrag.moved=true;
      rail.classList.add('dragging');
      const top=rail.getBoundingClientRect().top,thumb=$('windowThumb').getBoundingClientRect().height;
      const travel=rail.clientHeight-thumb;
      if(travel<=0)return;
      const fraction=(e.clientY-top-railDrag.grab*thumb)/travel;
      // Native scrolling clamps at both ends and paints both readers together.
      const reader=readers[0];
      reader.scrollTop=fraction*(reader.scrollHeight-reader.clientHeight);
      return;
    }
    const block=layout.sections[railIndex(e)],tip=$('railTip');
    const y=e.clientY-rail.getBoundingClientRect().top;
    tip.style.top=Math.max(1,Math.min(rail.clientHeight-31,y-14))+'px';
    text(tip,'Line '+(block.plus?block.b:block.a)+'   +'+block.plus+'  −'+block.minus);
    tip.hidden=false;
  };
  rail.onpointerleave=()=>$('railTip').hidden=true;
  rail.onpointerup=e=>{
    if(railDrag?.id!==e.pointerId||railDrag.moved||!layout||rail.hidden||railDrag.path!==now().path)return;
    const box=rail.getBoundingClientRect();
    if(e.clientX>=box.left&&e.clientX<=box.right&&e.clientY>=box.top&&e.clientY<=box.bottom)goChange(railIndex(e));
  };
  rail.onlostpointercapture=e=>{
    if(railDrag?.id!==e.pointerId)return;
    railDrag=null;
    rail.classList.remove('dragging');
  };
  function scrollMatch(previous){
    select(hit.row,hit.side);
    const first=readers[0],top=first.scrollTop,viewport=first.clientHeight;
    const inView=topOf(hit.row)>=top&&topOf(hit.row+1)<=top+viewport;
    if(!previous||!inView){
      const target=Math.max(0,topOf(hit.row)-viewport*.34);
      for(const v of readers)v.scrollTop=target;
    }
    // A different query changes every highlight. For the same query,
    // only the previous and next active lines need new markup.
    for(const v of readers){
      v.paintWindow(!previous);
      if(previous){
        v.repaintLine(previous.row);
        if(hit.row!==previous.row)v.repaintLine(hit.row);
      }
    }
    matchWidths();
    if(!layout.tops)for(const v of readers){
      const mark=v.querySelector('.activeHit');
      if(mark){
        const box=mark.getBoundingClientRect(),viewport=v.getBoundingClientRect();
        if(box.right>viewport.right-16||box.left<viewport.left+105){
          scrollColumns(v.scrollLeft+box.left-viewport.left-v.clientWidth*.5);
          break;
        }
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
    const previous=hit;
    hit=search.occurrence((index+search.total)%search.total);
    text($('matchCount'),(hit.n+1).toLocaleString()+' / '+search.total.toLocaleString());
    scrollMatch(previous);
  }
  function updateSearch(move){
    clearTimeout(searchTimer);searchTimer=null;
    if(!layout||$('findBar').hidden)return;
    const query=$('findQuery').value;
    const painted=search?.total;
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
    if(!painted&&!search?.total)return;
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
    const painted=search?.total;
    search=hit=positionsBeforeSearch=null;
    if(layout&&painted){readers.forEach(v=>v.paintWindow(true));drawRail()}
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
      if(matches.length){
        goFile(matches[0],'resume');
        (readers[0]||$('fileName')).focus({preventScroll:true});
      }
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
  $('wrapLines').onclick=changeWrap;
  $('fileBack').onclick=()=>stepFile(-1);
  $('fileNext').onclick=()=>stepFile(1);
  $('hunkBack').onclick=()=>stepChange(-1);
  $('hunkNext').onclick=()=>stepChange(1);
  $('sideBySide').onclick=()=>changeLayout(true);
  $('oneSide').onclick=()=>changeLayout(false);
  hideTests.onchange=hideDeleted.onchange=e=>{
    if(!snapshot)return;
    if(e.target.checked&&!matches.some(i=>included(files[i])))$('fileQuery').value='';
    load(snapshot);
    ensureFile(false);
  };
  $('showTests').onclick=()=>{
    hideTests.checked=hideDeleted.checked=false;
    $('fileQuery').value='';
    load(snapshot);
    if(listOpen)fileWindow.reveal(currentRow(),true);
    else (readers[0]||$('fileName')).focus({preventScroll:true});
  };
  async function copyPath(path,full=false){
    try{
      await navigator.clipboard.writeText(path);
      notify(full?'Full path copied':'Relative path copied');
    }catch{
      // The requested row may not be the open file in the header.
      $('pathText').value=path;
      $('pathDialog').showModal();
      $('pathText').select();
    }
  }
  $('copyPath').onclick=()=>copyPath(now().path);
  $('pathDialog').onclose=()=>{$('pathText').value=''};
  const fileMenu=$('fileMenu');
  let menuTarget=null;
  function closeFileMenu(restore=false){
    if(!menuTarget)return;
    const target=menuTarget;
    menuTarget=null;
    fileMenu.hidden=true;
    target.classList.remove('contextTarget');
    if(restore)target.focus({preventScroll:true});
  }
  function openFileMenu(e){
    const target=e.target.closest('.fileItem,#fileName');
    if(!target||!snapshot?.pathPrefix)return;
    e.preventDefault();
    closeFileMenu();
    // Capture the clicked path before a live update can replace the tree.
    const path=(target.file||now()).path,prefix=snapshot.pathPrefix;
    const full=prefix+path.replaceAll('/',prefix.at(-1));
    $('copyFullPath').onclick=()=>copyPath(full,true);
    $('copyRelativePath').onclick=()=>copyPath(path);
    menuTarget=target;
    target.classList.add('contextTarget');
    $('toast').hidden=true;
    fileMenu.hidden=false;
    // Keep the clicked filename visible, including on the bottom row.
    const box=target.getBoundingClientRect(),margin=6,height=fileMenu.offsetHeight;
    const x=e.type==='keydown'||!e.clientX&&!e.clientY?box.left+16:e.clientX;
    const y=box.bottom+height+margin<=innerHeight?box.bottom:box.top-height;
    fileMenu.style.left=Math.max(margin,Math.min(x,innerWidth-fileMenu.offsetWidth-margin))+'px';
    fileMenu.style.top=Math.max(margin,y)+'px';
    $('copyFullPath').focus({preventScroll:true});
  }
  bindMenu(fileMenu,closeFileMenu);
  $('diff').oncontextmenu=openFileMenu;
  $('diff').addEventListener('keydown',e=>{
    if(e.key==='ContextMenu'||e.shiftKey&&e.key==='F10')openFileMenu(e);
  });
  list.addEventListener('scroll',()=>closeFileMenu());
  addEventListener('resize',()=>closeFileMenu());
  addEventListener('blur',()=>closeFileMenu());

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
      const width=layout.width,previous=layout.tops;
      measureLayout();
      if(layout.tops!==previous){
        const target=topOf(first)+Math.min(offset,rowHeight(first)-1);
        for(const v of readers)v.scrollTop=target;
        // Reuse the highlighted text and the selection while resizing.
        for(const v of readers)for(const line of v.querySelectorAll('.sourceLine')){
          line.style.height=layout.tops?rowHeight(Number(line.dataset.line))+'px':'';
        }
      }
      for(const v of readers)v.paintWindow();
      matchWidths();
      if(layout.tops&&width!==layout.width&&!measureFrame)measureFrame=requestAnimationFrame(adjustWrap);
      if(layout.tops!==previous||layout.railHeight!==rail.clientHeight||layout.railWidth!==rail.clientWidth||
         layout.ratio!==Math.min(2,devicePixelRatio||1))drawRail();
      else placeThumb();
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
      '[':()=>stepFile(-1),']':()=>stepFile(1),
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
  return {load,browse,reset,memory,settings,key,drawRail,hasData:()=>!!snapshot};
})();
