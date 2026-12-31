'use strict';
// Keep only the active file in the reader. A new selection supersedes any
// pending read, even if the user has already switched back to that file.
function worktreeFiles(row,{request,cancelReads,current,home,state,message}){
  const url=(row.slice?'stories/':'worktrees/')+row.id+'/files';
  let inventory='',content='',file=null,page=0,generation=0;
  let reading=false,refreshAgain=false,warning='';
  let watching=null;

  async function watch(){
    if(watching!==null||document.hidden||!current()||!inventory||file&&!content)return;
    const known=inventory+(content?'.'+content:'');
    watching=generation;
    try{
      const signal=await request(url+'/wait','GET',known);
      if(signal===null)return;
    }catch{
      return; // Periodic refresh resumes when notifications are unavailable.
    }finally{watching=null}
    if(!document.hidden&&current()&&!reading)refresh();
  }
  function select(id,number){
    file=id;page=number;content='';
    generation++;
    cancelReads();
    refresh();
  }
  function clear(){
    if(Diff.hasData())row.savedViews.set('files',Diff.memory());
    Diff.reset();
    file=null;page=0;content='';
  }
  async function refresh(force=false){
    if(!current()||watching===generation&&!force)return;
    if(reading){
      if(force)refreshAgain=true;
      return;
    }
    reading=true;
    const visit=generation;
    try{
      const known=inventory+(content?'.'+content:'');
      const data=await request(url+(file?'/'+file+'/'+page:''),'GET',known,force);
      if(!current()||visit!==generation)return;
      if(!data)return home(row.slice?'Slice no longer available.':'Worktree no longer available.');
      if(data.reason){
        clear();
        inventory='';
        waiting('Files unavailable',data.reason,'alert');
        state('Paused','error');
        return;
      }
      if(!data.unchanged){
        inventory=data.version;
        warning=data.warning||'';
        if(!row.slice){
          const label=data.branch||'Detached HEAD';
          if(row.label!==label){
            row.label=label;
            text($('liveBranch').lastElementChild,label);
            $('liveBranch').title=label;
            document.title=label+' · PeekCub';
          }
        }
        if(data.files?.length===0){
          clear();
          waiting('No files yet','Watching for saves','folder');
        }else if(data.files||file&&'source' in data){
          // An omitted source is unchanged. An explicit null invalidates
          // the displayed bytes, including a temporarily locked file.
          if('source' in data)content=data.source?.version||'';
          if(data.source)page=data.source.page;
          Diff.browse(data,file,row.savedViews.get('files'),select);
        }
      }
      state('Live','ok');
      message(warning||(Diff.hasData()?'Read only · Updates on save':'Saved files appear automatically. No commit needed.'),!!warning);
    }catch{
      if(!current()||visit!==generation)return;
      inventory=content='';
      state('Reconnecting…','error');
      message('Refresh failed · Retrying…',true);
    }finally{
      reading=false;
      if(current()&&(refreshAgain||visit!==generation)){
        const again=refreshAgain;
        refreshAgain=false;
        refresh(again);
      }else watch();
    }
  }
  return {refresh};
}

function fileLabels(browsing){
  const list=browsing?'All files':'Changed files';
  text($('fileListTitle'),browsing?list:'Changes');
  for(const id of ['fileList','changedFiles'])$(id).setAttribute('aria-label',list);
  $('fileContent').setAttribute('aria-label',browsing?'Saved file':'Full file diff');
  $('resizeFiles').setAttribute('aria-label','Resize '+list.toLowerCase());
  for(const [id,verb,key] of [['toggleList','Toggle','B'],['closeList','Close','Esc']]){
    const name=verb+' '+list.toLowerCase();
    $(id).setAttribute('aria-label',name);
    $(id).title=name+' ('+key+')';
  }
  text($('jumpTitle'),browsing?'Go to line':'Jump to a change');
  $('jumpSide').hidden=browsing;
  $('sourcePages').hidden=true;
  $('diff').toggleAttribute('data-files',browsing);
}

function sourceSummary(file){
  if(!file.version)return file.note;
  const bytes=file.size,count=file.lines.length;
  const size=bytes>=1048576?(bytes/1048576).toFixed(1)+' MB':
    bytes>=1024?(bytes/1024).toFixed(1)+' KB':bytes===1?'1 byte':bytes+' bytes';
  const kind=file.view==='bytes'?'Hex preview':file.pages>1?'Text preview':
    count.toLocaleString()+(count===1?' line':' lines');
  return [kind,file.encoding,size].filter(Boolean).join(' · ');
}

function sourceMeta(file,read){
  const {id,page,pages}=file;
  $('meta').replaceChildren(icon('file'),sourceSummary(file));
  $('ending').textContent='';
  $('readerControls').classList.remove('editableRange');
  $('sourcePages').hidden=!(pages>1);
  const unit=pages>1?'page':'file';
  $('findQuery').placeholder='Find in '+unit;
  $('findBtn').title='Find in this '+unit+' (Ctrl+F)';
  if(!(pages>1))return;
  const input=$('sourcePage'),prev=$('sourcePrev'),next=$('sourceNext');
  if(document.activeElement!==input)input.value=page+1;
  text($('sourceTotal'),'/ '+pages.toLocaleString());
  prev.disabled=!page;
  next.disabled=page+1>=pages;
  prev.onclick=()=>read(id,page-1);
  next.onclick=()=>read(id,page+1);
  input.onkeydown=e=>{
    if(e.key!=='Enter')return;
    e.preventDefault();
    const number=Number(input.value);
    if(Number.isInteger(number)&&number>0&&number<=pages)read(id,number-1);
    else input.value=page+1;
  };
}
