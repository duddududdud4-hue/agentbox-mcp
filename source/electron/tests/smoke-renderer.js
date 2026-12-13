(async () => {
  const checks=[];
  const assert=(value,message)=>{if(!value)throw new Error(message);checks.push(message);};
  const pause=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  window.auditLayout = (name, root=document) => {
    const failures=[];
    const visible=node=>node.getClientRects().length&&getComputedStyle(node).visibility!=='hidden'&&Number(getComputedStyle(node).opacity)>0;
    const overlap=(a,b)=>Math.min(a.right,b.right)-Math.max(a.left,b.left)>2&&Math.min(a.bottom,b.bottom)-Math.max(a.top,b.top)>2;
    const label=node=>node.dataset.action||node.dataset.field||node.dataset.agentField||node.className||node.tagName;
    for(const container of root.querySelectorAll('.field-grid,.page-grid,.metrics,.profile-grid,.panel-actions,.agent-profile-footer,.toolbar,.tabs,.switch-row,.panel-head,.header-title,.header-right,.preview-controls,.modal-actions,.save-actions')) {
      const children=[...container.children].filter(visible);
      for(let a=0;a<children.length;a++)for(let b=a+1;b<children.length;b++)if(overlap(children[a].getBoundingClientRect(),children[b].getBoundingClientRect()))failures.push(`${container.className}: ${label(children[a])} / ${label(children[b])}`);
    }
    const controls=[...root.querySelectorAll('#content .btn,#content input.input,#content select,#content textarea,#content .agent-enable,#content .switch-track')].filter(visible);
    for(let a=0;a<controls.length;a++)for(let b=a+1;b<controls.length;b++) {
      if(controls[a].contains(controls[b])||controls[b].contains(controls[a]))continue;
      if(overlap(controls[a].getBoundingClientRect(),controls[b].getBoundingClientRect()))failures.push(`controls: ${label(controls[a])} / ${label(controls[b])}`);
    }
    for(const editor of root.querySelectorAll('.agent-profile-editor')) {
      const fields=editor.querySelector('.field-grid').getBoundingClientRect(),footer=editor.querySelector('.agent-profile-footer').getBoundingClientRect();
      if(footer.top-fields.bottom<24)failures.push('Agent actions must leave room for the select focus ring');
    }
    const main=document.querySelector('main');
    if(main.scrollWidth>main.clientWidth+1)failures.push('Horizontal overflow');
    if(failures.length)throw new Error(`${name}: ${failures.slice(0,12).join('; ')}`);
    return true;
  };
  async function until(test,timeout=20000){const end=Date.now()+timeout;while(!test()){if(Date.now()>end)throw new Error('Timeout');await pause(100);}}
  function contrast(node) {
    // getComputedStyle serialises color-mix() as color(srgb r g b / a) with 0..1 channels.
    const rgb=value=>{const colour=value.match(/[\d.]+/g).map(Number);if(value.startsWith('color(')){const [r,g,b,a=1]=colour;return [r*255,g*255,b*255,a];}if(colour.length===3)colour.push(1);return colour;};
    const foreground=rgb(getComputedStyle(node).color);
    let background=[0,0,0,0];
    for(let current=node;current;current=current.parentElement) {
      const next=rgb(getComputedStyle(current).backgroundColor), alpha=background[3]+next[3]*(1-background[3]);
      background=[0,1,2].map(i=>alpha?(background[i]*background[3]+next[i]*next[3]*(1-background[3]))/alpha:0).concat(alpha);
      if(alpha>=.999)break;
    }
    const luminance=colour=>colour.slice(0,3).map(value=>value/255).map(value=>value<=.04045?value/12.92:((value+.055)/1.055)**2.4).reduce((sum,value,index)=>sum+value*[.2126,.7152,.0722][index],0);
    const fg=luminance(foreground),bg=luminance(background);
    return (Math.max(fg,bg)+.05)/(Math.min(fg,bg)+.05);
  }
  function auditText(page,theme) {
    const selectors='.nav-label,.page-heading p,.field-label,.section-description,.input,select,.label-chip,.metric-description,.artifact-info small,.record-status,.btn.primary';
    const failures=[...document.querySelectorAll(selectors)].filter(node=>node.getClientRects().length&&!node.disabled&&contrast(node)<4.5).map(node=>`${node.className||node.tagName}: ${contrast(node).toFixed(2)}`);
    assert(!failures.length,`Readable text contrast on ${page} in ${theme}: ${failures.join(', ')||'at least 4.5:1'}`);
    assert(document.querySelector('#page-description').textContent===PAGE_DESCRIPTIONS[page],`Page explanation follows navigation on ${page} in ${theme}`);
  }
  await until(()=>state.config!==null && (state.config.setup_complete?document.querySelector('.usage-intro'):document.querySelector('#wizard-error')&&document.querySelector('#modal').open));
  if(!state.config.setup_complete) {
    assert(document.querySelector('#wizard-error')&&document.querySelector('#modal').open,'First-launch wizard opens');
    document.querySelector('[data-action="setup-save"]').click();
    await until(()=>state.config.setup_complete&&!document.querySelector('#modal').open);
    assert(state.config.setup_complete,'First-launch settings persist');
  }
  assert(typeof window.require==='undefined','Renderer has no Node access');
  assert(Boolean(window.agentbox)&&!window.agentbox.send,'Named preload API is available');
  assert(state.tools.length===85,'All 85 MCP tools are available');
  await navigate('connections',true);
  assert(document.querySelector('[data-action="copy-master-prompt"]')&&document.querySelector('.instructions-code').textContent.includes('quality_mode="thorough"'),'Master prompt is available on the connection page');
  await navigate('overview',true);
  assert(document.querySelector('.usage-intro'),'Real overview renders measured statistics');
  assert(document.querySelectorAll('.usage-metrics .metric-card').length===4,'Overview shows four statistics without workspace and recent task cards');
  const menuButton=document.querySelector('#sidebar-toggle'),mainWidth=document.querySelector('main').clientWidth;
  menuButton.click();await until(()=>document.documentElement.dataset.sidebar==='compact'&&!menuButton.dataset.pending);await pause(500);
  assert(document.querySelector('main').clientWidth>mainWidth&&menuButton.getAttribute('aria-expanded')==='false','Collapsing the sidebar makes more room and updates accessibility');
  assert(localStorage.getItem('agentbox-sidebar')==='compact','Sidebar preference persists locally');
  menuButton.click();await until(()=>document.documentElement.dataset.sidebar==='expanded'&&!menuButton.dataset.pending);
  assert(window.matchMedia('(prefers-reduced-motion: reduce)').matches,'QA requests reduced motion like Windows with animations disabled');
  document.querySelector('#theme-toggle').click();
  await until(()=>document.documentElement.dataset.theme==='light'&&!document.querySelector('#theme-toggle').dataset.pending);
  assert(document.documentElement.dataset.theme==='light'&&localStorage.getItem('agentbox-theme')==='light','Theme switch persists the light palette');
  assert(!dirty()&&getComputedStyle(document.documentElement).colorScheme==='light','Theme uses a light color scheme without changing server settings');
  document.querySelector('#theme-toggle').click();
  await until(()=>document.documentElement.dataset.theme==='dark'&&!document.querySelector('#theme-toggle').dataset.pending);
  assert(document.documentElement.dataset.theme==='dark','Theme switch returns to dark');
  await navigate('settings',true);
  assert(document.querySelector('.agent-profiles-panel')&&document.querySelectorAll('.agent-tab').length===1,'Settings show agent 1 as an ordinary agent tab');
  assert(document.querySelector('[data-agent-id="default"][data-agent-field="workspace"]')&&!document.querySelector('#content [data-field="workspace"]'),'Agent 1 folder is edited inside its own agent card');
  document.querySelector('[data-action="add-profile"]').click();
  await until(()=>state.config.agent_profiles.length===1&&!document.querySelector('[data-action="add-profile"]').dataset.pending);
  const secondProfile=state.config.agent_profiles[0];
  assert(document.querySelectorAll('.agent-tab').length===2&&document.querySelector('.agent-tab.active').dataset.agentId===secondProfile.id&&document.querySelector('.agent-profile-heading strong').textContent==='Агент 2','A new agent opens in its own tab as agent 2');
  assert(!/основн|дополнительн/i.test(document.querySelector('#content').textContent),'Settings do not split agents into main and additional');
  const profileName=document.querySelector('[data-agent-field="name"]');
  profileName.value='Второй сервис';profileName.dispatchEvent(new Event('input',{bubbles:true}));
  assert(document.querySelector('.agent-tab.active strong').textContent==='Второй сервис','Agent tab follows the edited name');
  const profileModel=document.querySelector('[data-agent-field="model"]');
  profileModel.value='opus-5.5';profileModel.dispatchEvent(new Event('change',{bubbles:true}));
  assert(dirty()&&state.draft.agent_profiles[0].name==='Второй сервис'&&state.draft.agent_profiles[0].model==='opus-5.5'&&state.draft.agent_name===state.config.agent_name,'Agent editor changes only the selected agent');
  await pause(850);profileModel.focus();
  assert(window.auditLayout('Settings with a focused model select'),'Agent profile actions do not overlap selects or their focus rings');
  const profileAccess=document.querySelector('[data-agent-field="access_mode"]');
  profileAccess.value='full';profileAccess.dispatchEvent(new Event('change',{bubbles:true}));
  document.querySelector('.agent-tab[data-agent-id="default"]').click();
  await until(()=>document.querySelector('.agent-profile-editor').dataset.agentEditor==='default');
  const firstName=document.querySelector('[data-agent-field="name"]');
  firstName.value='Первый сервис';firstName.dispatchEvent(new Event('input',{bubbles:true}));
  assert(state.draft.agent_name==='Первый сервис'&&state.draft.agent_profiles[0].name==='Второй сервис','Agent 1 has the same editable name as other agents');
  await save();
  assert(state.config.access_mode==='full'&&state.config.agent_profiles[0].access_mode==='full'&&state.config.agent_name==='Первый сервис','All agents can save Full access simultaneously');
  await refresh();await navigate('connections',true);
  const profilePicker=document.querySelector('[data-field="connection-profile"]');
  profilePicker.value=secondProfile.id;profilePicker.dispatchEvent(new Event('change',{bubbles:true}));
  assert(connectionConfig().bearer_token===secondProfile.token&&connectionConfig().bearer_token!==activeConfig().bearer_token,'Same MCP URL selects the second profile credential');
  assert(connectionConfig().workspace!==activeConfig().workspace,'A new agent starts in its own folder by default');
  assert([...profilePicker.options].map(option=>option.textContent).join('|')==='Агент 1 · Первый сервис|Агент 2 · Второй сервис','Connection picker numbers agents without a main agent');
  state.connectionProfile='default';
  await navigate('tools',true);state.toolGroup='blender';renderToolResults();
  assert([...document.querySelectorAll('.tool-row .tool-group')].every(node=>node.textContent===GROUPS.blender),'Tool group filtering remains available');
  const nav=document.querySelector('#navigation'), active=nav.querySelector('.nav-item.active');
  assert(nav.style.getPropertyValue('--nav-y')===`${active.offsetTop}px`,'Navigation marker follows the active page');
  assert(getComputedStyle(document.querySelector('#content > *')).animationName==='page-enter','Page entrance remains animated with reduced motion requested');
  state.toolGroup='all';await navigate('overview',true);
  showDownload('Загрузка Chromium 42%',true);
  assert(!document.querySelector('#download-banner').hidden && document.querySelector('#download-progress').value===42,'Download progress is visible on overview');
  await navigate('tools',true);
  assert(document.querySelector('.save-bar').hidden,'Saved settings do not show an unnecessary save panel');
  assert(!document.querySelector('#download-banner').hidden,'Download progress remains visible across pages');
  showDownload('',false);
  await navigate('tools',true);
  const search=document.querySelector('#tool-search');search.value='контрольную точку';search.dispatchEvent(new Event('input',{bubbles:true}));
  assert(document.querySelector('#tool-results').textContent.includes('restore_checkpoint'),'Russian tool search finds descriptions');
  state.toolQuery='';renderPage();
  const tool=document.querySelector('[data-tool="run_command"]');tool.checked=false;tool.dispatchEvent(new Event('change',{bubbles:true}));
  assert(dirty(),'Changing a tool marks settings dirty');
  assert(!document.querySelector('.save-bar').hidden,'Unsaved changes reveal the save panel');
  await save();assert(state.config.disabled_tools.includes('run_command'),'Tool change persists through Python bridge');
  assert(document.querySelector('.save-bar').hidden,'Successful save hides the save panel');
  tool.checked=true;state.draft.disabled_tools=state.draft.disabled_tools.filter(name=>name!=='run_command');await save();
  await navigate('settings',true);
  assert([...document.querySelectorAll('.switch input')].every(input=>input.getAttribute('aria-label')),'Settings switches have accessible names');
  assert(document.querySelector('[data-field="ngrok_token"]').closest('label').hidden,'Local mode hides ngrok fields');
  const tunnel=document.querySelector('[data-field="tunnel"]');tunnel.value='ngrok';tunnel.dispatchEvent(new Event('change',{bubbles:true}));
  assert(!document.querySelector('[data-field="ngrok_token"]').closest('label').hidden,'ngrok mode reveals credentials');
  discard();
  const port=document.querySelector('[data-field="port"]');port.value=String(state.config.port+1);port.dispatchEvent(new Event('input',{bubbles:true}));
  const navigation=navigate('gallery');await pause(50);
  assert(document.querySelector('#modal').open,'Navigation prompts for real unsaved changes');
  document.querySelector('[data-action="modal-cancel"]').click();await navigation;
  assert(state.page==='settings'&&dirty(),'Cancel retains settings and current page');discard();
  await navigate('tasks',true);await until(()=>state.records.length>=2);assert(state.records.length>=2,'Durable task history loads while server is stopped');
  const query=document.querySelector('#record-search');query.value='<script>';query.dispatchEvent(new Event('input',{bubbles:true}));
  assert(!document.querySelector('#record-list script'),'Record strings are escaped');
  state.recordQuery='';renderRecords();
  await navigate('gallery',true);assert(document.querySelector('.artifact-thumb img'),'Registered image thumbnails load');
  const tiles=document.querySelector('[data-action="gallery-view"][data-view="tiles"]');tiles.click();await until(()=>!tiles.dataset.pending);
  assert(document.querySelector('.gallery-tiles')&&localStorage.getItem('agentbox-gallery-view')==='tiles','Gallery tile layout persists locally');
  const masonry=document.querySelector('[data-action="gallery-view"][data-view="masonry"]');masonry.click();await until(()=>!masonry.dataset.pending);
  const portrait=state.gallery.find(record=>record.height>record.width),portraitImage=document.querySelector(`.artifact-card[data-id="${portrait.id}"] img`);
  await until(()=>portraitImage.naturalHeight>0);
  assert(Math.abs(portraitImage.clientWidth/portraitImage.clientHeight-portrait.width/portrait.height)<.02,'Masonry preserves portrait image proportions');
  const sort=document.querySelector('[data-field="gallery-sort"]');sort.value='oldest';sort.dispatchEvent(new Event('change',{bubbles:true}));
  assert(document.querySelector('.artifact-card').dataset.id===filteredGallery()[0].id&&Date.parse(filteredGallery()[0].created_at)<=Date.parse(filteredGallery().at(-1).created_at),'Gallery sorting shows oldest items first');
  sort.value='newest';sort.dispatchEvent(new Event('change',{bubbles:true}));
  const gallerySearch=document.querySelector('#gallery-search');gallerySearch.focus();gallerySearch.value='рендер';gallerySearch.dispatchEvent(new Event('input',{bubbles:true}));
  assert(document.querySelector('.artifact-card'),'Gallery search matches localized artifact types');
  renderSignature='';await refreshPage();
  assert(document.activeElement===gallerySearch&&gallerySearch.value==='рендер','Gallery polling preserves search input and focus');
  const purpose=document.querySelector('[data-field="gallery-purpose"]');purpose.value='browser';purpose.dispatchEvent(new Event('change',{bubbles:true}));
  assert(!document.querySelector('.artifact-card')&&document.querySelector('#gallery-results').textContent.includes('Ничего не найдено'),'Gallery purpose filter shows an honest empty result');
  purpose.value='all';purpose.dispatchEvent(new Event('change',{bubbles:true}));state.galleryQuery='';gallerySearch.value='';renderGalleryResults();
  await artifact(filteredGallery()[0].id);assert(document.querySelector('#preview-image'),'Full artifact preview opens');
  await until(()=>document.querySelector('#preview-image').naturalWidth>0);
  assert(document.querySelectorAll('.preview-thumbnail').length===state.gallery.length,'Preview filmstrip shows the current image sequence');
  document.querySelector('[data-action="preview-zoom"][data-delta=".5"]').click();
  assert(preview.zoom===1.5&&document.querySelector('#preview-stage').classList.contains('is-zoomed'),'Preview zoom changes the image and enables panning');
  setPreviewZoom(20);preview.x=1e6;preview.y=1e6;setPreviewZoom(preview.zoom);
  assert(preview.zoom===4&&preview.x<=Math.max(0,(document.querySelector('#preview-image').clientWidth*4-document.querySelector('#preview-stage').clientWidth)/2),'Preview zoom and panning stay within usable bounds');
  const firstImage=preview.id;document.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowRight',bubbles:true}));await until(()=>preview.record&&preview.id!==firstImage);
  assert(preview.zoom===1,'Keyboard image navigation resets zoom for the new image');
  document.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowLeft',bubbles:true}));await until(()=>preview.record&&preview.id===firstImage);
  assert(preview.id===firstImage,'Keyboard navigation returns to the previous image');
  document.querySelector('#modal').dispatchEvent(new Event('cancel',{cancelable:true}));
  assert(!document.querySelector('#modal').open&&preview.id===null,'Preview dismissal clears the active image');
  openPalette();document.querySelector('#palette-search').value='журнал';buildPalette();
  assert(paletteActions.some(entry=>entry.title==='Журнал'),'Command palette searches pages');
  await activatePalette(paletteActions.findIndex(entry=>entry.title==='Журнал'));assert(state.page==='logs','Palette navigates to selected page');
  document.querySelector('#server-control').click();
  const deadline=Date.now()+25000;
  while(!isOnline()){await refresh();if(Date.now()>deadline)throw new Error(state.live?.error||'Server startup timed out');await pause(200);}
  assert(isOnline(),'Electron launches its own Python MCP server');
  assert(document.querySelector('#header-status').textContent.includes('Подключён'),'Live online badge updates');
  assert(document.querySelector('#server-control').dataset.action==='stop','Global server control changes to stop while online');
  const runningPid=state.live.runtime.pid;
  const savedWorkspace=state.config.workspace, savedProfileWorkspace=state.config.agent_profiles[0].workspace;
  const savedPort=state.config.port;state.draft.port=savedPort+1;
  state.draft.workspace=savedWorkspace+'_live';state.draft.agent_profiles[0].workspace=savedProfileWorkspace+'_live';await save();
  assert(activeConfig().port===savedPort,'Running connection uses original port after config change');
  assert(activeConfig().workspace===state.config.workspace&&activeConfig().agent_profiles[0].workspace===state.config.agent_profiles[0].workspace,'Both workspace changes reach the running server through IPC');
  assert(state.live.runtime.pid===runningPid&&isOnline(),'Workspace change preserves the live server process');
  assert(pendingRestart(),'Port change is still marked as requiring a restart');
  const shared=savedWorkspace+'_shared';
  await navigate('settings',true);document.querySelector('.agent-tab[data-agent-id="default"]').click();
  const firstFolder=document.querySelector('[data-agent-id="default"][data-agent-field="workspace"]');
  firstFolder.value=shared;firstFolder.dispatchEvent(new Event('input',{bubbles:true}));
  document.querySelector('.agent-tab[data-agent-id="'+secondProfile.id+'"]').click();
  document.querySelector('[data-action="share-folder"][data-source-id="default"]').click();
  await until(()=>state.draft.agent_profiles[0].workspace===shared);
  assert(document.querySelector('#agent-folder-hint .agent-chip')?.textContent.includes('агентом 1'),'The editor shows that agents share one folder');
  await save();
  assert(state.config.workspace===state.config.agent_profiles[0].workspace&&activeConfig().workspace===state.config.workspace&&activeConfig().agent_profiles[0].workspace===state.config.workspace&&state.config.workspace.endsWith('_shared'),'Both agents can use one folder and switch to it while the server runs');
  assert(state.live.runtime.pid===runningPid&&isOnline(),'Switching both agents to a shared folder keeps the server process');
  state.draft.port=savedPort;await save();
  assert(!pendingRestart(),'A workspace-only change requires no restart');
  state.draft.workspace=savedWorkspace;state.draft.agent_profiles[0].workspace=savedProfileWorkspace;await save();
  assert(activeConfig().workspace===savedWorkspace&&activeConfig().agent_profiles[0].workspace===savedProfileWorkspace&&state.live.runtime.pid===runningPid,'Workspace changes can be reversed while the server keeps running');
  document.querySelector('#server-control').click();await until(()=>!state.live.running);await refresh();assert(!state.live.running,'Global server control stops its owned MCP server');
  await navigate('overview',true);
  for(const page of ['overview','connections','tools','tasks','gallery','settings','logs','help']) {
    await navigate(page,true);await pause(700);
    auditText(page,'dark');
    assert(window.auditLayout(`${page} / dark`),`No overlapping panels, fields or actions on ${page} in dark theme`);
    assert(document.querySelector('main').scrollWidth<=document.querySelector('main').clientWidth+1,`No horizontal overflow on ${page}`);
    assert(document.querySelector('#page-title').textContent===PAGES.find(item=>item[0]===page)[1],`Concise heading on ${page}`);
  }
  setTheme('light',false);
  for(const page of ['overview','connections','tools','tasks','gallery','settings','logs','help']) {
    await navigate(page,true);await pause(700);
    auditText(page,'light');
    assert(window.auditLayout(`${page} / light`),`No overlapping panels, fields or actions on ${page} in light theme`);
    assert(document.querySelector('main').scrollWidth<=document.querySelector('main').clientWidth+1,`No horizontal overflow in light theme on ${page}`);
  }
  setTheme('dark',false);
  await navigate('settings',true);
  const draft=structuredClone(state.draft);
  state.draft.agent_profiles.push({...state.draft.agent_profiles[0],id:'layout-third',name:'Очень длинное название второго внешнего сервиса для проверки компоновки',enabled:false});
  renderPage();markDirty();showDownload('Загрузка компонентов браузера 42%',true);
  document.querySelector('#toast').hidden=true;
  await pause(850);
  assert(window.auditLayout('Multiple profiles, download and unsaved changes'),'Multiple agent profiles, download banner and save panel fit together');
  showDownload('',false);state.draft=draft;markDirty();
  await navigate('overview',true);await pause(1000);
  polling=true;
  const originalUsage=structuredClone(state.live.usage), card=document.querySelector('.metric-card'), bar=document.querySelector('.usage-bar');
  state.live.usage.total.requests=1200;state.live.usage.total.input_tokens=20000;state.live.usage.total.output_tokens=10000;state.live.usage.total.busy_seconds=3661;
  state.live.usage.profiles[0].requests=1193;state.live.usage.profiles[1].requests=7;
  updateOverview();
  assert(document.querySelector('.metric-card')===card&&document.querySelector('.usage-bar')===bar,'Live statistics update existing cards and chart bars without rebuilding the page');
  if(!document.hidden){await pause(100);const value=Number(document.querySelector('[data-counter-key="total-requests"]').textContent.replace(/\D/g,''));assert(value>0&&value<1200,'Request counters interpolate between measured values');}
  await pause(950);
  assert(document.querySelector('[data-counter-key="total-requests"]').textContent===numberLabel(1200),'Animated counters settle on the exact measured number');
  assert(document.querySelector(`[data-counter-key="${state.live.usage.profiles[0].profile_id}-requests"]`).textContent===numberLabel(1193)&&document.querySelector(`[data-counter-key="${state.live.usage.profiles[1].profile_id}-requests"]`).textContent==='7','Each profile animates its own independent request count');
  assert(document.querySelector('[data-counter-key="total-busy"]').textContent==='1 ч 1 мин','Animated durations retain hours and minutes');
  assert(!window.AgentBoxMotion.pending.frame&&!window.AgentBoxMotion.pending.counters,'Motion stops requesting frames when counters finish');
  state.live.usage.total.requests=2400;updateOverview();
  Object.defineProperty(document,'hidden',{configurable:true,get:()=>true});
  document.dispatchEvent(new Event('visibilitychange'));
  assert(document.documentElement.hasAttribute('data-motion-paused')&&!window.AgentBoxMotion.pending.frame&&!window.AgentBoxMotion.pending.counters,'A hidden window pauses decorative animations and cancels pending counter frames');
  assert(document.querySelector('[data-counter-key="total-requests"]').textContent===numberLabel(2400),'Suspending animation leaves the final measured value visible');
  delete document.hidden;document.dispatchEvent(new Event('visibilitychange'));
  assert(!document.documentElement.hasAttribute('data-motion-paused'),'Decorative motion resumes when the window becomes visible');
  state.live.usage=originalUsage;updateOverview();polling=false;
  return {ok:true,checks};
})()
