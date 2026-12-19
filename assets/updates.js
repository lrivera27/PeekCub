'use strict';
// Only the local server talks to Git. A remote link opens on a deliberate click.
function updateNotice(request){
  const button=$('updateBtn'),auto=$('autoUpdate'),check=$('checkUpdate'),link=$('viewUpdate');
  let next=Infinity,busy=false,current=null,announced='';
  function show(info){
    current=info;
    const available=info.state==='available';
    const title=available?'Update available':'PeekCub updates';
    button.hidden=false;
    button.classList.toggle('available',available);
    button.title=available?'PeekCub update available':title;
    button.setAttribute('aria-label',button.title);
    auto.checked=info.enabled;
    check.disabled=info.checking;
    text(check,info.checking?'Checking…':'Check now');
    const labels={idle:info.enabled?'Ready to check':'Automatic checks are off',
      current:'PeekCub is up to date',available:'Update available',
      different:'This build is on a different revision',unavailable:'Couldn’t reach PeekCub on GitHub'};
    text($('updateState'),info.checking&&!available?'Checking for updates…':labels[info.state]);
    text($('updateSubject'),available?info.subject:info.state==='unavailable'?'You can keep reviewing files offline.':'');
    text($('buildId'),info.branch+' · '+info.version.slice(0,8)+(available?' → '+info.latest.slice(0,8):''));
    text($('updateTime'),info.offline?'Last check failed':info.checked?'Checked '+new Date(info.checked*1000).toLocaleTimeString([],{
      hour:'2-digit',minute:'2-digit'}):'');
    link.hidden=!available;
    if(available){
      link.href='https://github.com/lrivera27/PeekCub/compare/'+info.version+'...'+info.latest;
      if(announced!==info.latest){
        announced=info.latest;
        if(!$('updateDialog').open)notify('PeekCub update available');
      }
    }else link.removeAttribute('href');
    next=info.checking?Date.now()+850:info.enabled?Date.now()+Math.ceil(info.due*1000)+600:Infinity;
  }
  async function refresh(action=''){
    if(busy||!current)return;
    busy=true;
    auto.disabled=check.disabled=true;
    try{
      const path=action==='on'||action==='off'?'updates/'+action:'updates';
      const info=await request(path,action?'POST':'GET');
      if(info)show(info);
    }catch{
      auto.checked=current.enabled;
      check.disabled=false;
      next=Date.now()+15000;
      if(action)text($('updateState'),'Couldn’t reach the local app. Please try again.');
    }finally{
      busy=false;
      auto.disabled=false;
    }
  }
  button.onclick=()=>{$('updateDialog').showModal();refresh()};
  auto.onchange=()=>refresh(auto.checked?'on':'off');
  check.onclick=()=>refresh('check');
  return {show,tick(){if(Date.now()>=next)refresh()}};
}
