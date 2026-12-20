'use strict';
// Each folder owns a contiguous range in the same order used for next/previous
// file. Full paths distinguish siblings named alike in different parts of a repo.
const fileOrder=new Intl.Collator(undefined,{numeric:true});
function buildFileTree(items,grouped){
  const root={path:'',children:[]},folders=new Map(),files=[],leaves=[];
  for(const file of items){
    let parent=root;
    if(grouped){
      const parts=file.path.split('/');
      parts.pop();
      for(const name of parts){
        const path=parent.path?parent.path+'/'+name:name;
        if(!folders.has(path)){
          const folder={path,name,children:[]};
          folders.set(path,folder);
          parent.children.push(folder);
        }
        parent=folders.get(path);
      }
    }
    const node={file,path:file.path,name:basename(file.path)};
    parent.children.push(node);
    leaves.push(node);
  }
  function order(node){
    node.start=files.length;
    if(node.file)files.push(node.file);
    else{
      node.children.sort((a,b)=>Number(!!a.file)-Number(!!b.file)||
        fileOrder.compare(a.name,b.name)||fileOrder.compare(a.path,b.path));
      for(const child of node.children)order(child);
    }
    node.end=files.length;
  }
  order(root);
  return {root,folders,files,grouped,leaves,search:files.map(file=>file.path.toLowerCase())};
}

// Content-only updates can't affect sorting, folder counts or path searches.
// Verify the entire input order before updating the sorted file references.
function refreshFileTree(tree,items,grouped){
  if(!tree||tree.grouped!==grouped||tree.leaves.length!==items.length)return false;
  if(!items.every((file,i)=>tree.leaves[i].path===file.path))return false;
  items.forEach((file,i)=>{
    const node=tree.leaves[i];
    node.file=tree.files[node.start]=file;
  });
  return true;
}

function visibleFileTree(tree,query,collapsed){
  // Prefix counts keep badges accurate for filtered and folded subtrees.
  const terms=query.split(/\s+/),matches=[],rows=[];
  const prefix=query?new Uint32Array(tree.files.length+1):null;
  for(let i=0;i<tree.files.length;i++){
    if(!query||terms.every(word=>tree.search[i].includes(word)))matches.push(i);
    if(prefix)prefix[i+1]=matches.length;
  }
  const count=node=>prefix?prefix[node.end]-prefix[node.start]:node.end-node.start;
  const folders=[];
  const fileRows=new Map(),folderRows=new Map();
  let expanded=false,depth=0;
  for(const node of tree.folders.values())if(count(node))folders.push(node.path);
  function visit(parent,level){
    const children=parent.children.filter(count);
    children.forEach((node,index)=>{
      const closed=!node.file&&collapsed.has(node.path);
      const row={node,level,count:count(node),position:index+1,size:children.length,closed,index:rows.length};
      rows.push(row);
      (node.file?fileRows:folderRows).set(node.path,row);
      depth=Math.max(depth,level);
      if(!node.file&&!closed){
        expanded=true;
        visit(node,level+1);
      }
    });
  }
  visit(tree.root,0);
  return {rows,folders,matches,expanded,depth,fileRows,folderRows,collapsed,query};
}

// The tree's order, filter and accessibility coordinates cover the full review.
// Keep only the visible rows, a small scroll margin and the keyboard tab stop
// mounted. A focused row must survive even when scrolled out of the window.
function fileTreeWindow(list,create){
  const body=el('div','treeItems'),buttons=new Map();
  const height=32,margin=6,padding=7;
  list.style.setProperty('--tree-padding',padding+'px');
  body.style.setProperty('--row-height',height+'px');
  body.setAttribute('role','none');
  let rows=[],cursor=null;
  function mount(row,before){
    const button=create(row);
    button.setAttribute('role','treeitem');
    button.setAttribute('aria-level',row.level+1);
    button.setAttribute('aria-posinset',row.position);
    button.setAttribute('aria-setsize',row.size);
    button.style.setProperty('--depth',row.level);
    button.style.top=row.index*height+'px';
    button.tabIndex=row===cursor?0:-1;
    button.onfocus=()=>tabTo(row);
    buttons.set(row,button);
    body.insertBefore(button,before);
    return button;
  }
  function paint(){
    if(!rows.length)return;
    const first=Math.max(0,Math.floor(list.scrollTop/height)-margin);
    const end=Math.min(rows.length,Math.ceil((list.scrollTop+list.clientHeight)/height)+margin);
    for(const [row,button] of buttons){
      if(row===cursor||row.index>=first&&row.index<end)continue;
      button.remove();
      buttons.delete(row);
    }
    // Insert new neighbours around retained nodes, without moving focus.
    let next=null;
    if(cursor&&cursor.index>=end)next=buttons.get(cursor)||mount(cursor,null);
    for(let i=end-1;i>=first;i--)next=buttons.get(rows[i])||mount(rows[i],next);
    if(cursor&&cursor.index<first&&!buttons.has(cursor))mount(cursor,next);
  }
  function tabTo(row){
    if(!row||cursor===row)return;
    const previous=buttons.get(cursor);
    if(previous)previous.tabIndex=-1;
    cursor=row;
    if(!buttons.has(row))paint();
    buttons.get(row).tabIndex=0;
  }
  function reveal(row,focus=false){
    if(!row)return;
    const top=row.index*height,bottom=top+height+2*padding;
    if(top<list.scrollTop)list.scrollTop=top;
    else if(bottom>list.scrollTop+list.clientHeight)list.scrollTop=bottom-list.clientHeight;
    paint();
    if(focus)buttons.get(row)?.focus({preventScroll:true});
  }
  function page(direction){
    const step=Math.max(1,Math.floor((list.clientHeight-2*padding)/height)-1);
    return rows[Math.max(0,Math.min(rows.length-1,cursor.index+step*direction))];
  }
  function reset(next=[],target=null,scroll=0){
    rows=next;
    cursor=target;
    buttons.clear();
    body.replaceChildren();
    body.style.height=rows.length*height+'px';
    list.replaceChildren(body);
    list.scrollTop=scroll;
    paint();
  }
  list.onscroll=paint;
  new ResizeObserver(paint).observe(list);
  return {reset,reveal,tabTo,page,buttons,get cursor(){return cursor}};
}
