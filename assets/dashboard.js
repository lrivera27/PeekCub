
// A session secret arrives only in the fragment. No token or source in request URLs.
(() => {
  const token = location.hash.slice(1) || history.state?.peekcub;
  history.replaceState({peekcub: token}, '', '/');
  const rows = new Map(), groups = new Map();
  const refresh = 4000;
  let active = null, stopped = false, selection = 0, pending = 0;
  document.title = 'PeekCub · Reviews';

  function state(text, severity='') {
    $('status').textContent = text;
    $('status').dataset.state = severity;
  }

  function message(text, alert=false) {
    $('liveDetail').textContent = text;
    $('liveDetail').title = text;
    $('liveDetail').dataset.alert = alert ? 'yes' : 'no';
  }

  async function request(path, method='GET', version='') {
    const headers={Authorization:'Bearer '+token};
    if(version)headers['X-PeekCub-Version']=version;
    const response = await fetch('/api/' + path, {
      method, mode: 'same-origin', credentials: 'omit', cache: 'no-store', redirect: 'error',
      referrerPolicy: 'same-origin',
      headers, signal: AbortSignal.timeout(35000)
    });
    if (response.status === 404) return null;
    if (!response.ok) throw Error('Local request failed');
    return response.json();
  }

  function icon(d) {
    const node = document.createElementNS(NS, 'svg');
    node.setAttribute('viewBox','0 0 20 20');
    node.setAttribute('aria-hidden','true');
    svg('path', {d}, node);
    return node;
  }

  function ensureGroup({group:key,project}) {
    if (groups.has(key)) return groups.get(key);
    const group = el('section','watchGroup'), title = el('h3');
    title.append(icon('M2 5h6l2 2h8v10H2z M2 5V3h6l2 2h6v2'), el('span','',project));
    title.title = project;
    group.append(title);
    $('watchList').append(group);
    groups.set(key, group);
    return group;
  }

  function home(note='') {
    const button = active?.open;
    if(active&&model)active.saved=captureReview();
    selection++;
    active = null;
    releaseReview();
    document.title = 'PeekCub · Reviews';
    $('watchNotice').textContent = note;
    $('liveName').textContent = '';
    message('');
    button?.focus({preventScroll:true});
    if(!stopped)for(const item of rows.values())item.requested=0;
  }

  function forget(row) {
    if (!rows.has(row.id)) return;
    if (active === row) home('Review dismissed.');
    row.saved = null;
    rows.delete(row.id);
    row.node.remove();
    const group = groups.get(row.group);
    if (group && group.children.length === 1) {
      groups.delete(row.group);
      group.remove();
    }
    $('total').textContent = String(rows.size);
    $('emptyPanel').hidden = rows.size > 0;
  }

  async function dismiss(row) {
    if (row.closing) return;
    row.closing = true;
    const order = [...$('watchList').querySelectorAll('.unwatch')], n = order.indexOf(row.close);
    const focus = order[n+1] || order[n-1] || $('stopServer');
    try {
      await request('reviews/' + row.id, 'DELETE');
      forget(row);
      focus.focus({preventScroll:true});
    } catch {
      row.closing = false;
      $('watchNotice').textContent = 'Could not dismiss this review. Check the local server.';
    }
  }

  function describe(row) {
    const hint=[row.kind];
    if(row.binding&&row.binding!==row.label)hint.push(row.binding);
    if(row.kind==='Worktree'&&row.folder!==row.project)hint.push(row.folder);
    hint.push('from '+row.base.slice(0,7));
    if(row.included)hint.push(row.included+' named');
    if(row.summary.liveMap)hint.push('Live map');
    if(row.summary.staged)hint.push(row.summary.staged+' staged');
    hint.push(row.id.slice(0,6));
    row.hint.textContent=hint.join(' · ');
    row.open.title=[row.project,row.label,row.hint.textContent,'Base '+row.base,row.issue.textContent].join(' · ');
    if(active===row){
      $('liveName').textContent=row.project+' / '+row.label+' · '+row.hint.textContent;
      $('liveName').title=row.open.title;
      const title=row.label+' · '+row.project+' · PeekCub';
      if(document.title!==title)document.title=title;
    }
  }

  function nameRow(row,item) {
    row.project=item.project;
    row.label=item.label;
    row.heading.textContent=item.label;
    row.close.title='Dismiss '+item.project+' / '+item.label+' · '+item.id.slice(0,6)+' · Keep all files';
    row.close.setAttribute('aria-label',row.close.title);
  }

  function newRow(item) {
    const row = {...item, node: el('div','watchRow'), open: el('button','watchOpen'),
      close: el('button','unwatch','×'), count: el('span','fileTotal'),
      issue: el('span','watchIssue'), delta: el('span','numstat'), tip: el('span','revision')};
    const target = el('span','watchTarget');
    row.heading=el('span','watchLabel');
    row.hint=el('span','watchHint');
    target.append(row.heading,row.hint);
    nameRow(row,item);
    const glyph = item.kind === 'Proposal' ? 'M3 15L14 4l3 3L6 18H3z M12 6l3 3 M10 17h7' : item.kind === 'Worktree'
      ? 'M3 3h14v11H3z M7 17h6 M10 14v3 M6 6l2 2-2 2 M10 10h3'
      : 'M5 7a2 2 0 1 0 0-4 2 2 0 0 0 0 4v6 M5 13a2 2 0 1 0 0 4 2 2 0 0 0 0-4 M15 7a2 2 0 1 0 0-4 2 2 0 0 0 0 4q0 5-10 5';
    row.open.append(icon(glyph),target,row.issue,row.count,row.delta,row.tip);
    row.open.onclick = () => {
      if (!row.ready||row.closing||stopped||active===row) return;
      active = row;
      selection++;
      details(row);
    };
    row.close.onclick = () => dismiss(row);
    row.node.append(row.open,row.close);
    ensureGroup(item).append(row.node);
    rows.set(item.id,row);
    update(row,{state:'checking'});
    return row;
  }

  function update(row, s) {
    const waiting=s.liveMap&&s.state==='clean';
    const proposal = s.state==='proposal',changed = s.state==='changed',ready=proposal||changed||waiting;
    if (row.summary?.version && s.version && row.summary.version !== s.version) {
      row.node.classList.remove('updated');
      void row.node.offsetHeight;
      row.node.classList.add('updated');
    }
    row.summary = s;
    row.node.dataset.state = s.state;
    row.ready=ready;
    row.open.setAttribute('aria-disabled',String(!ready));
    row.issue.textContent = s.reason || (s.skipped?'Named files skipped':s.indexOnly?'Staged only':
      s.staged?'Saved files only':
      waiting?'Waiting for changes':s.state==='clean'?'No changes':ready?'':'Checking…');
    row.tip.textContent = s.tip || '';
    row.count.textContent = proposal ? s.count+(s.count===1?' signature':' signatures') :
      changed ? s.count+(s.count===1?' file':' files') : '';
    row.delta.hidden = !changed;
    if (changed) stats(row.delta,s.added,s.removed);
    else row.delta.replaceChildren();
    describe(row);
    if (active===row) {
      if(waiting){
        if(mode!=='waiting'){
          releaseReview();row.saved=null;row.visible='';
          mode='waiting';document.body.dataset.mode=mode;
          $('watchNotice').textContent='';
          $('backHome').focus();
        }
        message(s.skipped?'Named files skipped · Check ignore settings':'Watching for changes',s.skipped);
      }
      else if (s.state==='clean') home(row.label+' has no changes.');
      else if (!ready) {
        if(!model&&mode!=='waiting') $('watchNotice').textContent=row.issue.textContent;
        else message('Paused · '+row.issue.textContent,true);
      }
      else if (!model || s.version !== row.visible) details(row);
      else if (proposal) message('Proposed · '+row.base.slice(0,7));
      else if (s.indexOnly)message('Staged only · Worktree matches base',true);
      else if (s.skipped)message('Named files skipped · Custom ignores',true);
      else if (model.mapIssue)message(model.mapIssue,true);
      else if (model.automatic)message(s.staged?s.staged+' staged · Saved files · Inferred map':'Live · Inferred map');
      else if (s.staged)message(s.staged+' staged · Showing saved files only'+(s.stale?' · Map outdated':''),true);
      else if (s.liveMap&&!model.routes.length)message('Live diff · No matching functions');
      else message(s.stale?'Diff live · Map needs refresh':'Live',s.stale);
    }
  }

  async function details(row) {
    if (row.loading===selection || stopped || active!==row) return;
    const seq=selection,opening=!model&&mode!=='waiting';
    row.loading=seq;
    if(opening)$('watchNotice').textContent='Opening '+row.label+'…';
    const timer=setTimeout(()=>{if(!opening&&selection===seq&&row.loading===seq)message('Updating…')},500);
    try {
      const editing=()=>model?.proposal&&(model.proposal.draft||$('inputDialog').open);
      // A local draft must survive polling. Only check metadata until it closes.
      const summaryOnly=!!editing();
      const data = await request('reviews/' + row.id + (summaryOnly?'':'/view'),'GET',
                                 opening||summaryOnly?'':row.visible);
      if (active!==row || selection!==seq || row.closing || stopped) return;
      if (!data) {forget(row); return}
      const {model: snapshot, ...summary} = data;
      if (summary.state==='proposal' && summary.version!==row.visible && (summaryOnly||editing())){
        message('Proposal updated · Reopen to load',true);
        return;
      }
      if (!snapshot) {
        update(row,summary);
        return;
      }
      if(opening || snapshot.proposal || !refreshDiff(snapshot)){
        const prior=opening?null:model;
        const previous=opening?row.saved:captureReview();
        if(previous && row.visible!==summary.version){
          if(!(snapshot.automatic||snapshot.named)||!previous.map?.key)previous.map=null;
          if(snapshot.liveMap&&snapshot.routes.length&&!model?.routes.length&&!opening)previous.mode='map';
        }
        loadReview(snapshot,previous);
        if(!opening&&(snapshot.automatic||snapshot.named))highlightUpdates(prior);
      }
      row.visible = summary.version;
      update(row,summary);
      if (opening) $('backHome').focus();
    } catch {
      if (active!==row || selection!==seq || stopped) return;
      if (opening)home('Could not open this review. Select it again to retry.');
      else message('Refresh failed · Showing previous review',true);
    } finally {
      clearTimeout(timer);
      if(row.loading===seq)row.loading=null;
    }
  }

  async function refreshRow(row) {
    if (row.pending || row.closing || row.loading || stopped || !rows.has(row.id)) return;
    row.pending = true;
    row.requested=Date.now();
    pending++;
    try {
      const data = await request('reviews/'+row.id);
      if (!rows.has(row.id) || row.closing || stopped || row===active) return;
      if (!data)forget(row);
      else update(row,data);
    } catch {
      if (rows.has(row.id) && !stopped && row!==active) update(row,{state:'unavailable',reason:'Refresh failed'});
    } finally {
      row.pending = false;
      pending--;
    }
  }

  async function poll() {
    if (stopped) return;
    try {
      const items = await request('reviews');
      if (stopped) return;
      const present = new Set(items.map(i=>i.id));
      for (const row of rows.values()) if (!present.has(row.id)) forget(row);
      const queue = items.map(item=>{
        const row=rows.get(item.id)||newRow(item);
        row.included=item.included;
        if(row.project!==item.project||row.label!==item.label){
          if(row.project!==item.project){
            const title=ensureGroup(item).firstElementChild;
            title.querySelector('span').textContent=title.title=item.project;
          }
          nameRow(row,item);
          describe(row);
        }
        return row;
      });
      $('total').textContent = String(rows.size);
      $('emptyPanel').hidden = !!rows.size;
      state('Live','ok');
      if(active)details(active);
      queue.sort((a,b)=>(a.requested||0)-(b.requested||0));
      async function worker() {
        while (queue.length && !stopped && pending<4) {
          const row=queue.shift();
          if(row===active || row.requested && Date.now()-row.requested<(active?20000:refresh-100))continue;
          await refreshRow(row);
          if(!stopped && !row.pending && row.summary?.state!=='checking'){
            $('checked').textContent='Last result '+new Date().toLocaleTimeString();
          }
        }
      }
      for(let i=0;i<3;i++)worker();
      if(!rows.size)$('checked').textContent='';
    } catch {
      state('Disconnected','error');
      $('checked').textContent = 'Retrying…';
      if (active)message('Disconnected · Showing previous review',true);
    } finally {
      if (!stopped) setTimeout(poll, refresh);
    }
  }

  $('backHome').onclick = () => home();
  $('stopServer').onclick = async () => {
    stopped=true;
    home();
    $('stopServer').disabled=true;
    try {
      await request('stop','POST');
      state('Stopping');
      $('checked').textContent = '';
      $('stopServer').disabled = true;
      $('watchList').hidden = $('emptyPanel').hidden = true;
      $('watchNotice').textContent = 'Stop requested. The terminal confirms shutdown. Restart to resume these reviews.';
    } catch {
      stopped=false;$('stopServer').disabled=false;
      state('Stop unconfirmed','error');
      $('watchNotice').textContent='Check the terminal. Use Ctrl+C there if the server is running.';
      poll();
    }
  };
  if (token) poll();
  else {
    state('Private session','error');
    $('watchNotice').textContent = 'Open the private link printed in your PeekCub terminal.';
    $('stopServer').disabled = true;
  }
})();
