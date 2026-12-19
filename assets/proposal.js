// Proposals resolve only the pinned declarations supplied by the local reader.
// An edit is a visual experiment. It cannot read files or write to the server.
function proposalMap(plan,text){
  const refs=[],flows=[],ancestors=[];
  const lines=text.replace(/\r\n?/g,'\n').split('\n');
  if(new TextEncoder().encode(text).length>16384)throw Error('Use up to 16 KiB.');
  for(const [i,line] of lines.entries()){
    if(!line)continue;
    const fail=why=>{throw Error('Line '+(i+1)+' · '+why)};
    if(!line.trim()||/[\x00-\x1f\u202a-\u202e\u2066-\u2069]/u.test(line))fail('Use spaces and one signature per line.');
    if(line.startsWith('# ')){
      const title=line.slice(2);
      if(!title||title.trim()!==title||Array.from(title).length>120)fail('Use a short flow name.');
      if(flows.length&&!ancestors.length)fail('The previous flow is empty.');
      flows.push({name:title,title,steps:[]});
      ancestors.length=0;
      continue;
    }
    if(refs.length===40)fail('Use up to 40 signatures.');
    if(!flows.length)flows.push({name:plan.title,title:plan.title,steps:[]});
    const steps=flows.at(-1).steps;
    const row=line.trimStart(),level=(line.length-row.length)/2;
    if(!Number.isInteger(level)||level>ancestors.length||level>12||!level&&steps.length)
      fail('Indent calls by two spaces or start a new # Flow title.');
    const parent=level?ancestors[level-1]:-1;
    let source=null,file,code;
    if(row.startsWith('+ ')){
      if(parent<0)fail('Use file:+ signature for a new root.');
      file=refs[steps[parent][1]].file;
      code=row.slice(2);
    }else{
      const added=row.match(/^([^:]+):\+ (.+)$/);
      if(added){
        file=added[1];code=added[2];
        if(/[\\:]/.test(file)||file.split('/').some(s=>!s||s==='.'||s==='..'||s.toLowerCase()==='.git'||/[. ]$/.test(s)))
          fail('Use a relative file path.');
      }else{
        const arrow=row.indexOf(' -> ');
        source=arrow<0?row:row.slice(0,arrow);
        if(!Object.hasOwn(plan.signatures,source))fail('Use a name or location in this proposal, or + for a new function.');
        file=plan.files?.[source]??source.split(':')[0];
        code=arrow<0?plan.signatures[source]:row.slice(arrow+4);
      }
    }
    if(!code.trim()||code.trim()!==code||Array.from(code).length>512)fail('Use a short declaration.');
    const current=source&&plan.signatures[source],owner=base(file).replace(/\.[^.]+$/,'');
    const versions=[source?{file,owner,code:current}:null,{file,owner,code}];
    ancestors.length=level;
    ancestors.push(steps.length);
    steps.push([parent,refs.length]);
    refs.push({file,owner,source,versions,line:i,level,helper:!source,changed:!!source&&current!==code,context:current===code});
  }
  if(!ancestors.length)throw Error('Each flow needs a root signature.');
  for(const flow of flows)flow.focus=Math.max(0,flow.steps.findIndex(([,k])=>!refs[k].context));
  return {refs,routes:flows};
}

function readDraft(){
  const text=$('planText').value.replace(/\n+$/,'');
  $('formError').textContent='';
  try{return proposalMap(model.proposal,text)}
  catch(error){
    $('formError').textContent=error.message;
    const line=Number(error.message.match(/^Line (\d+)/)?.[1])-1;
    if($('rawPlan').hidden){
      $('planFields').querySelector('[data-line="'+line+'"]')?.focus();
    }else $('planText').focus();
    return null;
  }
}

function showEditor(fields,focusLine=null){
  const map=fields?readDraft():null;
  if(fields&&!map)return;
  $('formError').textContent='';
  $('showFields').setAttribute('aria-pressed',String(fields));
  $('showOutline').setAttribute('aria-pressed',String(!fields));
  $('rawPlan').hidden=fields;
  const panel=$('planFields');
  panel.hidden=!fields;
  panel.replaceChildren();
  if(!fields){
    $('planText').focus();
    return;
  }
  const lines=$('planText').value.split('\n');
  const original=model.proposal.text.split('\n');
  for(const route of map.routes){
    const group=el('fieldset');
    group.append(el('legend','',route.title));
    for(const [,key] of route.steps){
      const ref=map.refs[key],row=el('label'),input=el('input');
      const line=lines[ref.line],old=ref.versions[0]?.code;
      const prefix=ref.source?'  '.repeat(ref.level)+ref.source:line.slice(0,-ref.versions[1].code.length);
      row.style.setProperty('--depth',Math.min(ref.level,5));
      row.append(el('span','',ref.source||ref.file+' · new'));
      input.value=ref.versions[1].code;
      input.dataset.line=ref.line;
      input.autocomplete='off';
      input.spellcheck=false;
      input.autocapitalize='off';
      input.oninput=()=>{
        const code=input.value;
        const suffix=ref.source?(code===old?'':' -> '+code):code;
        lines[ref.line]=prefix+suffix;
        $('planText').value=lines.join('\n');
        input.classList.toggle('modified',lines[ref.line]!==original[ref.line]);
        $('formError').textContent='';
      };
      input.classList.toggle('modified',line!==original[ref.line]);
      row.append(input);
      group.append(row);
    }
    panel.append(group);
  }
  const input=panel.querySelector('[data-line="'+focusLine+'"]')||panel.querySelector('input');
  input.focus({preventScroll:true});
  if(focusLine!==null)input.scrollIntoView({block:'center'});
  else panel.scrollTop=0;
}

function editProposal(){
  const plan=model.proposal;
  $('planText').value=plan.draft??plan.text;
  $('inputDialog').showModal();
  syncPulse();
  showEditor(true,trace===null?null:info(selected).line);
}

function applyProposal(){
  const map=readDraft();
  if(!map)return;
  const plan=model.proposal,text=$('planText').value.replace(/\n+$/,'');
  plan.draft=text===plan.text?null:text;
  plan.copied=false;
  $('copyChanges').hidden=!plan.draft;
  $('copyChanges').textContent=model.proposalKey?'Copy changes':'Copy outline';
  $('inputDialog').close();
  Object.assign(model,map);
  routes=model.routes;
  setMap('map');
  (plan.draft?$('copyChanges'):$('editPlan')).focus();
}

function feedback(plan){
  // A one-off file has no registered version for an agent to revise.
  if(!model.proposalKey)return plan.draft;
  const old=plan.text.split('\n'),lines=plan.draft.split('\n');
  const header='@revise '+model.proposalKey;
  const complete=header+' all\n'+plan.draft;
  // Keep the original indentation. Structural edits can always use the full outline.
  if(lines.length!==old.length)return complete;
  const patch=[header];
  lines.forEach((line,i)=>{if(line!==old[i])patch.push((i+1)+' '+line)});
  const text=patch.join('\n');
  return new TextEncoder().encode(text).length<new TextEncoder().encode(complete).length?text:complete;
}

$('copyChanges').onclick=async()=>{
  const plan=model.proposal,text=feedback(plan);
  try{
    await navigator.clipboard.writeText(text);
    if(model?.proposal!==plan)return;
    plan.copied=true;
    $('copyChanges').textContent='Copied · Paste in chat';
  }catch{
    if(model?.proposal!==plan)return;
    $('copyText').value=text;
    $('copyDialog').showModal();
    syncPulse();
    $('copyText').select();
  }
};
$('copyText').oncopy=()=>{model.proposal.copied=true};
$('copyDialog').onclose=()=>{$('copyText').value=''};
$('showFields').onclick=()=>showEditor(true);
$('showOutline').onclick=()=>showEditor(false);
$('editPlan').onclick=editProposal;
$('cancelInput').onclick=()=>$('inputDialog').close();
$('resetInput').onclick=()=>{
  $('planText').value=model.proposal.text;
  showEditor($('rawPlan').hidden);
};
$('applyInput').onclick=applyProposal;
$('inputDialog').addEventListener('keydown',e=>{
  if(e.key==='Enter'&&(e.ctrlKey||e.metaKey)){e.preventDefault();applyProposal()}
});
