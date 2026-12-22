'use strict';
// The inventory already names the common Git directory with an opaque group ID.
// Cards and the worktree table use the same rows, including their live summaries.
function repositoryIndex(open){
  const cards=new Map(),list=$('repoList');
  const collator=new Intl.Collator(undefined,{numeric:true,sensitivity:'base'});
  const shortDate=new Intl.DateTimeFormat(undefined,{month:'short',day:'numeric',year:'numeric'});

  function ordered(){
    return [...cards.values()].sort((a,b)=>
      collator.compare(a.name,b.name)||collator.compare(a.location,b.location));
  }

  function card(id){
    const node=el('button','repoCard'),heading=el('span','repoHeading');
    const glyph=el('span','repoGlyph'),labels=el('span','repoLabels');
    const title=el('span','repoName'),path=el('span','repoLocation');
    const last=el('span','repoLatest'),subject=el('span','repoCommit'),date=el('span','repoDate');
    const footer=el('span','repoFooter'),count=el('span','repoCount');
    const status=el('span','repoStatus'),notice=el('span','repoWarning'),delta=el('span','numstat');
    glyph.append(icon('repo'));
    labels.append(title,path);
    heading.append(glyph,labels,status);
    last.append(icon('commit'),subject,date);
    footer.append(icon('branch'),count,notice,delta,icon('right'));
    node.type='button';
    node.append(heading,last,footer);
    node.onclick=()=>open(id);
    return {id,node,title,path,last,subject,date,count,notice,status,delta};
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

  function sync(rows){
    const groups=new Map();
    for(const row of rows){
      if(!groups.has(row.group))groups.set(row.group,[]);
      groups.get(row.group).push(row);
    }
    for(const [id,repo] of cards)if(!groups.has(id)){
      cards.delete(id);
      repo.node.remove();
    }
    for(const [id,members] of groups){
      const repo=cards.get(id)||card(id);
      cards.set(id,repo);
      const primary=members.find(item=>item.primary)||members[0];
      const latest=members.reduce((a,b)=>(a.committed??0)>=(b.committed??0)?a:b,primary);
      repo.members=members;
      repo.signature=members.map(row=>row.id+':'+row.oid+':'+row.binding).join('|');
      locationHints(members);
      repo.name=primary.project;
      repo.location=primary.location;
      repo.search=[repo.name,...members.map(r=>r.location)].join(' ').toLowerCase();
      text(repo.title,repo.name);
      text(repo.path,repo.location);
      repo.node.title=repo.location;
      text(repo.subject,latest.subject||latest.label);
      text(repo.date,latest.committed?shortDate.format(new Date(latest.committed*1000)):'');
      repo.last.title=['Latest commit',latest.subject,latest.label,latest.oid].filter(Boolean).join(' · ');
      text(repo.count,members.length+(members.length===1?' worktree':' worktrees'));
    }
    ordered().forEach((repo,i)=>{
      if(list.children[i]!==repo.node)list.insertBefore(repo.node,list.children[i]||null);
    });
  }

  function paint(repo){
    let changed=0,unknown=0,checking=0,added=0,removed=0;
    for(const row of repo.members){
      const summary=row.summary;
      if(summary.state==='changed'){
        changed++;
        added+=summary.added||0;
        removed+=summary.removed||0;
      }
      if(summary.state==='checking'||(summary.state==='clean'&&!row.lastCheck))checking++;
      else if(summary.skipped||!['changed','clean'].includes(summary.state))unknown++;
    }
    const label=changed?changed+' changed':checking?'Checking…':unknown?'Check needed':'Clean';
    const detail=unknown?unknown+' incomplete':checking&&changed?checking+' checking':'';
    text(repo.status,label);
    text(repo.notice,detail);
    repo.notice.hidden=!detail||(!changed&&!checking);
    repo.delta.hidden=!changed||!!checking||!!unknown;
    if(!repo.delta.hidden)stats(repo.delta,added,removed);
    const state=changed?'changed':checking?'checking':unknown?'unavailable':'clean';
    if(repo.node.dataset.state!==state)repo.node.dataset.state=state;
    const description=[repo.name,repo.location,repo.subject.textContent,repo.count.textContent,label,
      repo.notice.hidden?'':detail,repo.delta.hidden?'':added+' additions, '+removed+' deletions']
      .filter(Boolean).join(' · ');
    if(repo.node.getAttribute('aria-label')!==description)repo.node.setAttribute('aria-label',description);
    return {changed,checking};
  }

  function filter(terms){
    let shown=0,changed=0,checking=0,trees=0;
    for(const repo of cards.values()){
      const hidden=!terms.every(word=>repo.search.includes(word));
      if(repo.node.hidden!==hidden)repo.node.hidden=hidden;
      for(const row of repo.members)row.matches=!hidden;
      if(hidden)continue;
      shown++;
      trees+=repo.members.length;
      const state=paint(repo);
      changed+=state.changed;
      checking+=state.checking;
    }
    text($('repoSummary'),trees+(trees===1?' worktree':' worktrees')+
      (changed?' · '+changed+' with changes':'')+(checking?' · Checking '+checking+'…':''));
    return {shown,checking};
  }

  return {sync,filter,all:ordered,
    get:id=>cards.get(id),get size(){return cards.size},
    results:()=>list.querySelectorAll('.repoCard:not([hidden])')};
}
