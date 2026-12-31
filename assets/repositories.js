'use strict';
// The catalog contains only repository identities. A visit fills in that
// project's worktrees and keeps the controls available for Back and Forward.
function repositoryIndex(open){
  const cards=new Map(),list=$('repoList');
  const collator=new Intl.Collator(undefined,{numeric:true,sensitivity:'base'});

  function ordered(){
    return [...cards.values()].sort((a,b)=>
      collator.compare(a.name,b.name)||collator.compare(a.location,b.location));
  }

  function card({group:id,project:name,location}){
    const entry=el('div','repoEntry'),node=el('button','repoCard'),heading=el('span','repoHeading');
    const glyph=el('span','repoGlyph'),labels=el('span','repoLabels');
    const worktrees=el('span','repoWorktrees'),commits=el('button','repoCommits');
    glyph.append(icon('repo'));
    labels.append(el('span','repoName',name),el('span','repoLocation',location));
    heading.append(glyph,labels,icon('right'));
    worktrees.append(icon('branch'),'Worktrees');
    commits.append(icon('commit'),'Commits');
    node.type=commits.type='button';
    node.append(heading,worktrees);
    node.title=commits.title=location;
    node.setAttribute('aria-label','Worktrees · '+name+' · '+location);
    commits.setAttribute('aria-label','Commits · '+name+' · '+location);
    node.onclick=()=>open(id,'trees',node);
    commits.onclick=()=>open(id,'commits',commits);
    entry.append(node,commits);
    return {id,entry,node,name,location,search:(name+' '+location).toLowerCase(),members:[],loaded:false};
  }

  function include(item){
    const repo=cards.get(item.group)||card(item);
    cards.set(repo.id,repo);
    return repo;
  }

  function sync(items){
    const present=new Set(items.map(item=>item.group));
    for(const [id,repo] of cards)if(!present.has(id)){
      cards.delete(id);
      repo.entry.remove();
    }
    items.forEach(include);
    ordered().forEach((repo,i)=>{
      if(list.children[i]!==repo.entry)list.insertBefore(repo.entry,list.children[i]||null);
    });
  }

  // The compact list only needs the shortest unique folder suffix. Keep
  // the full path for Worktrees, the accessible label and the tooltip.
  function locationHints(members){
    const counts=new Map();
    const paths=members.map(row=>{
      const parts=row.location.split(/(?<=[\\/])/);
      const suffixes=[];
      for(const part of parts.reverse()){
        const path=part+(suffixes.at(-1)||'');
        suffixes.push(path);
        counts.set(path,(counts.get(path)||0)+1);
      }
      return suffixes;
    });
    members.forEach((row,i)=>{
      const name=paths[i].find(path=>counts.get(path)===1)||row.location;
      const prefix=row.location.slice(0,row.location.length-name.length);
      row.hint.replaceChildren(el('span','pathPrefix',prefix),name);
    });
  }

  function update(repo,members){
    repo.members=members;
    repo.loaded=true;
    repo.signature=members.map(row=>row.id+':'+row.oid+':'+row.binding).join('|');
    locationHints(members);
  }

  function filter(terms){
    let shown=0;
    for(const repo of cards.values()){
      const hidden=!terms.every(word=>repo.search.includes(word));
      if(repo.entry.hidden!==hidden)repo.entry.hidden=hidden;
      if(!hidden)shown++;
    }
    return shown;
  }

  return {sync,include,update,filter,all:ordered,
    get:id=>cards.get(id),get size(){return cards.size},
    results:()=>list.querySelectorAll('.repoEntry:not([hidden]) .repoCard')};
}
