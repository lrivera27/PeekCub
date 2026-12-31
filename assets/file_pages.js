'use strict';

// Keep the sidebar and file navigation live while reading one bounded page.
function pagedFile(panes,file,load,labels,saved){
  let current,hex=saved?.hex||false;
  const language=sourceSyntax.language(file.path),format=language.toUpperCase();
  const styleLimit=4096,pageLimit=styleLimit*2;
  // Each side can enter a different block. Never reuse states across file versions.
  const pageStates=[new Map(),new Map()];
  const viewer=el('section','pageViewer'),bar=el('div','pageBar'),body=el('pre','pageBody');
  body.tabIndex=0;
  body.setAttribute('aria-label',file.path);
  viewer.append(bar,body);
  panes.append(viewer);

  function button(title,number,enabled=true){
    const b=el('button','smallButton',title);
    b.disabled=!enabled;
    b.onclick=()=>show(number);
    bar.append(b);
  }
  function controls(data){
    const {number,pages,sizes}=data;
    const name=data.preview?format+' preview':file.note;
    const title=sizes?name+' · '+sizes.map(n=>n.toLocaleString()).join(' → ')+' bytes':name;
    bar.replaceChildren(el('strong','',title));
    if(data.preview){
      const toggle=el('button','smallButton',hex?'Show '+format:'Show hex');
      toggle.onclick=()=>{
        hex=!hex;
        text(toggle,hex?'Show '+format:'Show hex');
        contents(data);
      };
      bar.append(toggle);
    }
    if(pages<2)return;
    if(data.previousChange!=null)button('Previous difference',data.previousChange);
    button('Previous page',number-1,number>0);
    const input=el('input');
    input.type='number';
    input.setAttribute('aria-label','Page number');
    input.min=1;input.max=pages;input.value=number+1;
    input.onkeydown=e=>{
      if(e.key==='Enter'&&input.value&&input.reportValidity())show(input.valueAsNumber-1);
    };
    bar.append(input,el('span','','of '+pages.toLocaleString()));
    button('Next page',number+1,number+1<pages);
    if(data.nextChange!=null)button('Next difference',data.nextChange);
  }
  function patch(value){
    // A patch interleaves two source streams. Hunk headers skip unknown
    // lines, so a block from an earlier hunk must not color the next one.
    const scan=language==='plain'?null:sourceSyntax.scanner(language);
    const states=pageStates.map(pages=>pages.get(current)??null);
    let group=el('span'),start=0,comments=0,inHunk=current>0;
    function row(offset,end,sign){
      const line=value.slice(offset,end);
      const side=sign==='-'?0:1;
      if(sign===' ')states[0]=scan(line,states[0],null);
      let cursor=0;
      function add(stop,kind){
        const left=cursor;
        cursor=stop;
        if(kind!=='comment'||comments>=styleLimit)return;
        group.append(value.slice(start,offset+left),el('span','comment',line.slice(left,stop)));
        start=offset+stop;
        comments++;
      }
      states[side]=scan(line,states[side],{compact:true,add});
    }
    // Group adjacent lines so a page of single-character additions stays cheap.
    for(let n=0;n<value.length;){
      const sign=value[n],kind=sign==='+'?'added':sign==='-'?'removed':sign==='@'?'range':'';
      if(kind!==group.className){
        group.append(value.slice(start,n));
        body.append(group);
        group=el('span',kind);
        start=n;
      }
      const end=value.indexOf('\n',n);
      if(sign==='@'){
        inHunk=true;
        states.fill(null);
      }
      if(scan&&inHunk&&' +-'.includes(sign))row(n+1,end<0?value.length:end,sign);
      if(end<0)break;
      n=end+1;
    }
    group.append(value.slice(start));
    body.append(group);
    pageStates.forEach((pages,side)=>pages.set(current+1,states[side]));
  }
  function bytes(data){
    const sides=[data.before,data.after];
    const lines=el('div','byteLines');
    for(let i=0;i<Math.max(...sides.map(s=>s.length));i+=32){
      const offset=(data.offset+i/2).toString(16).padStart(8,'0');
      const rows=sides.map(s=>s.slice(i,i+32));
      for(const side of [0,1]){
        const row=rows[side];
        if(!row||side&&row===rows[0])continue;
        const line=el('div','byteLine'),same=rows[0]===rows[1];
        line.append(el('span','byteOffset',offset+'  '),el('b','',same?'  ':side?'+ ':'− '));
        const hex=el('span'),ascii=el('span','byteText');
        // One span per run lets an unbroken page of unchanged or added bytes
        // render without thousands of single-character elements.
        let prior='',digits='',characters='';
        function flush(){
          if(!digits)return;
          hex.append(el('span',prior,digits));
          ascii.append(el('span',prior,characters));
          digits=characters='';
        }
        for(let n=0;n<row.length;n+=2){
          const pair=row.slice(n,n+2),code=parseInt(pair,16);
          const cls=pair===rows[1-side].slice(n,n+2)?'':side?'added':'removed';
          if(cls!==prior){flush();prior=cls}
          digits+=pair+' ';
          characters+=code>=32&&code<=126?String.fromCharCode(code):'.';
        }
        flush();
        line.append(hex,ascii);
        lines.append(line);
      }
    }
    body.append(el('div','byteLegend','− '+labels[0]+'    + '+labels[1]),lines);
  }
  function previewPage(value,changes=[],side=0){
    const code=el('code','previewPage');
    const rows=value.split('\n'),states=pageStates[side];
    const read=sourceSyntax.reader(language,rows,states.get(current));
    // Offsets for both syntax and word changes refer to the original page.
    // Reserve space for comments after a dense run of ordinary tokens.
    const ranges=[];
    let start=0;
    for(let n=0;n<rows.length&&ranges.length<pageLimit;n++){
      const compact=ranges.length>=styleLimit;
      let cursor=start;
      for(const {end,kind} of read(n,compact)){
        if(!kind){cursor=start+end;continue}
        const prior=ranges.at(-1);
        if(compact&&prior?.kind===kind&&cursor===start&&prior.end===start-1){
          prior.end=start+end;
          cursor=prior.end;
          continue;
        }
        if(cursor>(prior?.end||0))ranges.push({end:cursor,kind:''});
        cursor=start+end;
        ranges.push({end:cursor,kind});
      }
      start+=rows[n].length+1;
    }
    if(value.length>(ranges.at(-1)?.end||0))ranges.push({end:value.length,kind:''});
    renderCode(code,value,ranges,changes,null,-1);
    states.set(current+1,read.end());
    return code;
  }
  function contents(data){
    body.replaceChildren();
    if(data.preview&&!hex){
      const pair=el('div','previewPages');
      const edits=wordChanges(data.preview[0].text,data.preview[1].text,true);
      data.preview.forEach(({text,encoding},side)=>{
        if(!encoding)return;
        const pane=el('section',side?'after':'before');
        const heading=[side?'After':'Before',labels[side],encoding].join(' · ');
        pane.append(el('strong','',heading),previewPage(text,edits[side],side));
        pair.append(pane);
      });
      body.append(pair);
    }else if(data.view==='bytes')bytes(data);
    else if(data.view==='patch')patch(data.text.replaceAll('\r','␍'));
    else if(language!=='plain')body.append(previewPage(data.text));
    else body.textContent=data.text;
  }
  async function show(number,position){
    const switching=current!==undefined;
    current=number;
    const navigating=bar.contains(document.activeElement);
    viewer.setAttribute('aria-busy','true');
    bar.replaceChildren(el('strong','',file.note));
    body.textContent='Reading page…';
    try{
      const data=await load(file.version,number);
      if(!viewer.isConnected)return;
      if(!data||data.reason)throw Error(data?.reason||'File unavailable. Refresh the review.');
      controls(data);
      contents(data);
      // A fresh page body starts at the origin. Writing scroll offsets
      // unconditionally would force layout before the first paint.
      if(switching||position?.top)body.scrollTop=position?.top||0;
      if(switching||position?.left)body.scrollLeft=position?.left||0;
    }catch(error){
      if(!viewer.isConnected)return;
      body.textContent=error.message;
      button('Retry',number);
    }finally{
      viewer.removeAttribute('aria-busy');
      if(navigating&&viewer.isConnected&&document.activeElement===document.body)body.focus({preventScroll:true});
    }
  }
  show(saved?.number||0,saved);
  return ()=>({number:current,top:body.scrollTop,left:body.scrollLeft,hex});
}
