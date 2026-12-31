'use strict';

// Keep the sidebar and file navigation live while reading one bounded page.
function pagedFile(panes,file,load,labels,saved){
  let current,hex=saved?.hex||false;
  const language=structuredSyntax.language(file.path),format=language?.toUpperCase();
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
    // Group adjacent lines so a page of single-character additions stays cheap.
    let prior='',start=0;
    for(let n=0;n<value.length;){
      const kind=value[n]==='+'?'added':value[n]==='-'?'removed':value[n]==='@'?'range':'';
      if(kind!==prior){
        body.append(el('span',prior,value.slice(start,n)));
        prior=kind;start=n;
      }
      const end=value.indexOf('\n',n);
      if(end<0)break;
      n=end+1;
    }
    body.append(el('span',prior,value.slice(start)));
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
    const read=structuredSyntax.reader(language,rows,states.get(current));
    // New files may contain an entire page of tiny tokens. Bound the
    // number of spans just as the regular reader bounds its visible rows.
    let budget=4096,start=0,index=0;
    for(let n=0;n<rows.length;n++){
      if(n)code.append('\n');
      if(budget<=0){
        code.append(rows.slice(n).join('\n'));
        break;
      }
      // Page-wide changes use character offsets. Clip each one to this
      // source line so syntax and changed fragments can share their spans.
      const end=start+rows[n].length,edits=[];
      while(changes[index]&&changes[index][1]<=start)index++;
      for(let i=index;changes[i]&&changes[i][0]<end;i++){
        edits.push([Math.max(0,changes[i][0]-start),Math.min(end,changes[i][1])-start]);
      }
      start=end+1;
      renderCode(code,rows[n],language,edits,null,-1,()=>{
        const ranges=read(n);
        budget-=ranges.length+1;
        return ranges;
      });
    }
    if(language==='sql')states.set(current+1,read.end());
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
    else if(language)body.append(previewPage(data.text));
    else body.textContent=data.text;
  }
  async function show(number,position){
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
      body.scrollTop=position?.top||0;
      body.scrollLeft=position?.left||0;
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
