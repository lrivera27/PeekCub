'use strict';
// Only the local server talks to Git. A remote link opens on a deliberate click.
function updateNotice(request,reopen){
  const button=$('updateBtn'),auto=$('autoUpdate'),check=$('checkUpdate'),link=$('viewUpdate');
  const install=$('installUpdate'),warning=$('updateError');
  let next=Infinity,busy=false,current=null,announced='',switching=false;
  function show(info){
    current=info;
    const available=info.state==='available',installed=info.state==='installed',working=info.installing;
    const title=working?'Updating…':available?'Update available':'PeekCub updates';
    button.hidden=!available&&!working;
    $('menuUpdate').hidden=false;
    button.classList.toggle('available',available);
    text(button.querySelector('span'),title);
    button.title=available&&!working?'PeekCub update available':title;
    button.setAttribute('aria-label',button.title);
    auto.checked=info.enabled;
    auto.disabled=working||installed;
    check.hidden=installed||working;
    check.disabled=info.checking;
    text(check,info.checking?'Checking…':'Check now');
    install.hidden=!available||!info.target;
    install.disabled=info.checking||working;
    text(install,working?'Updating…':info.canRestart?'Update and restart':'Update');
    const labels={idle:info.enabled?'Ready to check':'Automatic checks are off',
      current:'PeekCub is up to date',available:'Update available',
      installed:info.reopen?'Restarting PeekCub…':'Update installed',
      different:'This build is on a different revision',unavailable:'Couldn’t reach PeekCub on GitHub'};
    text($('updateState'),working?'Updating PeekCub…':info.checking&&!available?'Checking for updates…':labels[info.state]);
    text($('updateSubject'),available?info.subject:info.state==='unavailable'?'You can keep reviewing files offline.':'');
    text($('buildId'),info.branch+' · '+info.version.slice(0,8)+((available||installed)?' → '+info.latest.slice(0,8):''));
    text($('updateTime'),info.offline?'Last check failed':info.checked?'Checked '+new Date(info.checked*1000).toLocaleTimeString([],{
      hour:'2-digit',minute:'2-digit'}):'');
    let help='Only PeekCub’s GitHub repository is checked. You choose when to install.';
    if(available&&info.target)help=info.target==='archive'?
      'Replaces this PeekCub app with the version shown above. Your stories and settings stay here.':
      'Updates PeekCub’s main checkout only if it has no local changes. Your stories and settings stay here.';
    if(working)help='Verifying the version from GitHub and preparing the new app. Keep this window open.';
    if(installed)help=info.reopen?'Opening the updated viewer in this window.':'Close and reopen PeekCub to use the new version.';
    text($('updateHelp'),help);
    warning.hidden=!info.installError;
    text(warning,info.installError||'');
    link.hidden=!available||working;
    if(available){
      link.href='https://github.com/lrivera27/PeekCub/compare/'+info.version+'...'+info.latest;
      if(announced!==info.latest){
        announced=info.latest;
        if(!$('updateDialog').open)notify('PeekCub update available');
      }
    }else link.removeAttribute('href');
    next=installed?Infinity:working||info.checking?Date.now()+500:
      info.enabled?Date.now()+Math.ceil(info.due*1000)+600:Infinity;
    if(installed&&info.reopen&&!switching){
      switching=true;
      reopen(info.reopen);
    }
  }
  async function refresh(action=''){
    if(busy||!current)return;
    busy=true;
    if(action)auto.disabled=check.disabled=install.disabled=true;
    try{
      const path=action==='install'?'updates/install/'+current.latest:
        action==='on'||action==='off'?'updates/'+action:'updates';
      const info=await request(path,action?'POST':'GET');
      if(!info)throw Error('Updates unavailable');
      show(info);
    }catch{
      show(current);
      next=Date.now()+1500;
      if(action){
        text(warning,action==='install'?'The update could not start. Check again for the latest version.':
          'Couldn’t reach the local app. Please try again.');
        warning.hidden=false;
      }
    }finally{busy=false}
  }
  button.onclick=()=>{$('updateDialog').showModal();refresh()};
  auto.onchange=()=>refresh(auto.checked?'on':'off');
  check.onclick=()=>refresh('check');
  install.onclick=()=>refresh('install');
  return {show,tick(){if(Date.now()>=next)refresh()}};
}
