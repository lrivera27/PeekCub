'use strict';
// Each folder owns a contiguous range in the same order used for next/previous
// file. Full paths distinguish siblings named alike in different parts of a repo.
const fileOrder=new Intl.Collator(undefined,{numeric:true});
function buildFileTree(items,grouped){
  const root={path:'',children:[]},folders=new Map(),files=[];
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
    parent.children.push({file,path:file.path,name:basename(file.path)});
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
  return {root,folders,files};
}

function visibleFileTree(tree,query,collapsed){
  // Prefix counts keep badges accurate for filtered and folded subtrees.
  const terms=query.split(/\s+/),matches=[],rows=[];
  const prefix=new Uint32Array(tree.files.length+1);
  tree.files.forEach((file,index)=>{
    const path=file.path.toLowerCase();
    if(!query||terms.every(word=>path.includes(word)))matches.push(index);
    prefix[index+1]=matches.length;
  });
  const count=node=>prefix[node.end]-prefix[node.start];
  const folders=[];
  let expanded=false,depth=0;
  for(const node of tree.folders.values())if(count(node))folders.push(node.path);
  function visit(parent,level){
    const children=parent.children.filter(count);
    children.forEach((node,index)=>{
      const closed=!node.file&&collapsed.has(node.path);
      rows.push({node,level,count:count(node),position:index+1,size:children.length,closed});
      depth=Math.max(depth,level);
      if(!node.file&&!closed){
        expanded=true;
        visit(node,level+1);
      }
    });
  }
  visit(tree.root,0);
  return {rows,folders,matches,expanded,depth};
}
