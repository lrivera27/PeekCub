// Proposals resolve only the pinned declarations supplied by the local reader.
// An edit is a visual experiment. It cannot read files or write to the server.
function proposalMap(plan,text){
  const refs=[],steps=[],ancestors=[];
  const lines=text.replace(/\r\n?/g,'\n').split('\n');
  if(lines.length>40 || new TextEncoder().encode(text).length>16384)
    throw Error('Use up to 40 lines and 16 KiB.');
  for(const [i,line] of lines.entries()){
    const fail=why=>{throw Error('Line '+(i+1)+' · '+why)};
    if(!line.trim()||/[\x00-\x1f\u202a-\u202e\u2066-\u2069]/u.test(line))fail('Use spaces and one signature per line.');
    const row=line.trimStart(),level=(line.length-row.length)/2;
    if(!Number.isInteger(level)||level>ancestors.length||level>12||!level&&i)
      fail('Start with one caller. Indent each child by two spaces.');
    const parent=level?ancestors[level-1]:-1;
    let source=null,file,code;
    if(row.startsWith('+ ')){
      if(parent<0)fail('Use file:+ signature for a new root.');
      file=refs[parent].file;
      code=row.slice(2);
    }else{
      const added=row.match(/^([^:]+):\+ (.+)$/);
      if(added){
        file=added[1];code=added[2];
        if(/[\\:]/.test(file)||file.split('/').some(s=>!s||s==='.'||s==='..'||s.toLowerCase()==='.git'||/[. ]$/.test(s)))
          fail('Use a relative file path.');
      }else{
        const loc=row.match(/^(([^:]+):[1-9]\d*(?:-[1-9]\d*)?)(?: -> (.+))?$/);
        if(!loc||!Object.hasOwn(plan.signatures,loc[1]))fail('Use a location from the original outline or + for a new function.');
        source=loc[1];file=loc[2];code=loc[3]??plan.signatures[source];
      }
    }
    if(!code.trim()||code.trim()!==code||Array.from(code).length>512)fail('Use a short declaration.');
    const current=source&&plan.signatures[source],owner=base(file).replace(/\.[^.]+$/,'');
    const versions=[source?{file,owner,code:current}:null,{file,owner,code}];
    ancestors.length=level;
    ancestors.push(refs.length);
    steps.push([parent,refs.length]);
    refs.push({file,owner,source,versions,helper:!source,changed:!!source&&current!==code,context:current===code});
  }
  const focus=Math.max(0,refs.findIndex(r=>r.helper||r.changed));
  return {refs,routes:[{name:plan.title,title:plan.title,steps,focus}]};
}

function editProposal(){
  const plan=model.proposal;
  $('planText').value=plan.draft??plan.text;
  $('formError').textContent='';
  $('inputDialog').showModal();
  $('planText').focus();
  $('planText').setSelectionRange(0,0);
  $('planText').scrollLeft=0;
}

function applyProposal(){
  const plan=model.proposal,text=$('planText').value.replace(/\n+$/,'');
  let map;
  try{map=proposalMap(plan,text)}
  catch(error){
    $('formError').textContent=error.message;
    $('planText').focus();
    return;
  }
  plan.draft=text===plan.text?null:text;
  $('inputDialog').close();
  cameras.clear();
  Object.assign(model,map);
  routes=model.routes;
  setRoute(0,'map');
  $('editPlan').focus();
}

$('editPlan').onclick=editProposal;
$('cancelInput').onclick=()=>$('inputDialog').close();
$('resetInput').onclick=()=>{
  $('planText').value=model.proposal.text;
  $('formError').textContent='';
  $('planText').focus();
};
$('applyInput').onclick=applyProposal;
$('planText').addEventListener('keydown',e=>{
  if(e.key==='Enter'&&(e.ctrlKey||e.metaKey)){e.preventDefault();applyProposal()}
});
