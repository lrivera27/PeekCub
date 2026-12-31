'use strict';
// Only the local server talks to Git. A remote link opens on a deliberate click.
function updateNotice(request,reopen){
  const button=$('updateBtn'),auto=$('autoUpdate'),check=$('checkUpdate'),link=$('viewUpdate');
  const install=$('installUpdate'),warning=$('updateError');
  let next=Infinity,pending=null,current=null,announced='',switching=false,follow=null;
  function projectLink(){
    link.hidden=false;
    link.href='https://github.com/lrivera27/PeekCub#update-peekcub';
    text(link.firstChild,'Open PeekCub on GitHub ');
  }
  function show(info){
    clearTimeout(follow);
    button.hidden=false;
    $('menuUpdate').hidden=false;
    const offline=info.state==='offline';
    if(offline||info.state==='source'){
      auto.parentElement.hidden=check.hidden=$('buildId').parentElement.hidden=true;
      text($('updateState'),offline?'Update checks are off for this session':'Local source copy');
      text($('updateHelp'),offline?'Reopen PeekCub without --no-update-check to check for updates.':
        'Open the portable app or run PeekCub from its official main checkout to update in place.');
      if(!offline)projectLink();
      return;
    }
    current=info;
    const available=info.state==='available',installed=info.state==='installed',working=info.installing;
    const title=working?'Updating…':available?'Update available':'PeekCub updates';
    button.classList.toggle('available',available);
    text(button.querySelector('span'),available||working?title:'Updates');
    button.title=available&&!working?'PeekCub update available':title;
    button.setAttribute('aria-label',button.title);
    auto.checked=info.enabled;
    auto.parentElement.hidden=!!info.manualOnly;
    auto.disabled=working||installed;
    check.hidden=installed||working;
    check.disabled=info.checking;
    text(check,info.checking?'Checking…':'Check now');
    install.hidden=!available||!info.target;
    install.disabled=info.checking||working;
    text(install,working?'Updating…':info.canRestart?'Update and restart':'Update');
    const labels={idle:info.manualOnly?'Identify this copy':info.enabled?'Ready to check':'Automatic checks are off',
      current:'PeekCub is up to date',available:'Update available',
      installed:info.reopen?'Restarting PeekCub…':'Update installed',
      unrecognized:'No matching published version found',
      different:'This build is on a different revision',unavailable:'Couldn’t reach PeekCub on GitHub'};
    text($('updateState'),working?'Updating PeekCub…':info.checking&&!available?'Checking for updates…':labels[info.state]);
    text($('updateSubject'),available?info.subject:info.state==='unavailable'?'You can keep reviewing files offline.':'');
    text($('buildId'),info.version?info.branch+' · '+info.version.slice(0,8)+
      ((available||installed)?' → '+info.latest.slice(0,8):''):'Portable app · Unknown version');
    text($('updateTime'),info.offline?'Last check failed':info.checked?'Checked '+new Date(info.checked*1000).toLocaleTimeString([],{
      hour:'2-digit',minute:'2-digit'}):'');
    let help='Only PeekCub’s GitHub repository is checked. You choose when to install.';
    if(!info.version)help='Check now compares this app with recent versions from GitHub. Your files stay on this computer.';
    if(info.state==='unrecognized')help='This copy may have local edits. Use a fresh PeekCub app to update safely.';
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
      text(link.firstChild,'View changes on GitHub ');
      link.href='https://github.com/lrivera27/PeekCub/compare/'+info.version+'...'+info.latest;
      if(announced!==info.latest){
        announced=info.latest;
        if(!$('updateDialog').open)notify('PeekCub update available');
      }
    }else if(info.state==='unrecognized')projectLink();
    else link.removeAttribute('href');
    const busy=working||info.checking;
    next=installed?Infinity:busy?Date.now():info.enabled?Date.now()+Math.ceil(info.due*1000):Infinity;
    // Wait on the update worker independently of the dashboard's refresh
    // cadence. A short delay also bounds retries if all wait slots are busy.
    if(busy)follow=setTimeout(()=>{if(!document.hidden)refresh()},50);
    if(installed&&info.reopen&&!switching){
      switching=true;
      reopen(info.reopen);
    }
  }
  async function refresh(action=''){
    if(!current||pending&&!action)return;
    // Check now or Install can be clicked while the dialog is reading its
    // status. Honor the click and discard any older response.
    const visit=pending={};
    if(action)auto.disabled=check.disabled=install.disabled=true;
    try{
      const path=action==='install'?'updates/install/'+current.latest:
        action==='on'||action==='off'?'updates/'+action:
        !action&&(current.installing||current.checking)?'updates/wait':'updates';
      const info=await request(path,action?'POST':'GET');
      if(!info)throw Error('Updates unavailable');
      if(pending===visit)show(info);
    }catch{
      if(pending!==visit)return;
      show(current);
      clearTimeout(follow);
      next=Date.now()+1500;
      if(action){
        text(warning,action==='install'?'The update could not start. Check again for the latest version.':
          'Couldn’t reach the local app. Please try again.');
        warning.hidden=false;
      }
    }finally{if(pending===visit)pending=null}
  }
  button.onclick=()=>{$('updateDialog').showModal();refresh()};
  auto.onchange=()=>refresh(auto.checked?'on':'off');
  check.onclick=()=>refresh('check');
  install.onclick=()=>refresh('install');
  return {show,tick(){if(Date.now()>=next)refresh()}};
}
