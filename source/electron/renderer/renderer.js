'use strict';
const api = window.agentbox;
const $ = selector => document.querySelector(selector);
const escape = value => String(value ?? '').replace(/[&<>"']/g, character => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[character]));
const ICONS = {
  overview:'<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
  link:'<path d="M10 13a5 5 0 0 0 7 .2l3-3a5 5 0 0 0-7-7l-2 2M14 11a5 5 0 0 0-7-.2l-3 3a5 5 0 0 0 7 7l2-2"/>',
  settings:'<path d="M3 6h8m4 0h6M3 12h2m4 0h12M3 18h12m4 0h2"/><circle cx="13" cy="6" r="2"/><circle cx="7" cy="12" r="2"/><circle cx="17" cy="18" r="2"/>',
  tools:'<path d="m8 3-5 3v6l5 3 5-3V6L8 3Zm0 0v6m-5-3 5 3 5-3M8 9v6M16 11l5 3v6l-5 3-5-3v-4m5-5v6l5-3m-5 3v6"/>',
  tasks:'<path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01"/>',
  image:'<rect x="3" y="3" width="18" height="18" rx="3"/><circle cx="8" cy="8" r="2"/><path d="m3 17 5-5 5 5 4-4 4 4"/>',
  terminal:'<path d="m5 6 6 6-6 6m8 0h6"/>',
  help:'<circle cx="12" cy="12" r="9"/><path d="M9.5 8a2.7 2.7 0 0 1 5.2.8c0 2-2.7 2-2.7 4.2m0 3h.01"/>',
  search:'<circle cx="10.5" cy="10.5" r="6.5"/><path d="m16 16 5 5"/>',
  shield:'<path d="m12 3 8 3v5c0 5-8 10-8 10S4 16 4 11V6l8-3Z"/><path d="m8 11 3 3 5-5"/>',
  refresh:'<path d="M20 7v5h-5M4 17v-5h5M6 7a7 7 0 0 1 12-1l2 3M4 15l2 3a7 7 0 0 0 12-1"/>',
  play:'<path d="m8 4 12 8-12 8V4Z"/>', stop:'<rect x="6" y="6" width="12" height="12" rx="2"/>',
  arrow:'<path d="M4 12h16m-6-6 6 6-6 6"/>', upRight:'<path d="M6 18 18 6M6 6h12v12"/>',
  folder:'<path d="M3 7V5a2 2 0 0 1 2-2h5l3 3h6a2 2 0 0 1 2 2v11a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7Z"/>',
  check:'<path d="m5 12 4 4L19 6"/>', clock:'<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  copy:'<rect x="8" y="8" width="13" height="13" rx="2"/><path d="M16 8V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h3"/>',
  eye:'<path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12Z"/><circle cx="12" cy="12" r="3"/>',
  code:'<path d="m8 6-6 6 6 6m8-12 6 6-6 6M14 4l-4 16"/>',
  globe:'<circle cx="12" cy="12" r="9"/><ellipse cx="12" cy="12" rx="4" ry="9"/><path d="M3 12h18"/>',
  cube:'<path d="m12 2 9 5v10l-9 5-9-5V7l9-5Zm0 10v10M3 7l9 5 9-5"/>',
  desktop:'<rect x="2" y="3" width="20" height="14" rx="2"/><path d="M8 21h8m-4-4v4"/>',
  x:'<path d="m6 6 12 12M6 18 18 6"/>', download:'<path d="M12 3v12m-5-5 5 5 5-5M4 17v4h16v-4"/>',
  spark:'<path d="m12 3 2.6 6.4L21 12l-6.4 2.6L12 21l-2.6-6.4L3 12l6.4-2.6L12 3Z"/>',
  activity:'<path d="M3 12h4l3-8 4 16 3-8h4"/>',
  sun:'<circle cx="12" cy="12" r="4"/><path d="M12 2v2m0 16v2M2 12h2m16 0h2M5 5l1.5 1.5m11 11L19 19M5 19l1.5-1.5m11-11L19 5"/>',
  moon:'<path d="M20.5 13.3A8.7 8.7 0 0 1 10.7 3.5a9 9 0 1 0 9.8 9.8Z"/>',
  sidebar:'<rect x="3" y="4" width="18" height="16" rx="3"/><path d="M9 4v16m-3-11v6"/>',
  tiles:'<rect x="3" y="3" width="7" height="7" rx="2"/><rect x="14" y="3" width="7" height="7" rx="2"/><rect x="3" y="14" width="7" height="7" rx="2"/><rect x="14" y="14" width="7" height="7" rx="2"/>',
  masonry:'<rect x="3" y="3" width="7" height="11" rx="2"/><rect x="14" y="3" width="7" height="6" rx="2"/><rect x="3" y="18" width="7" height="3" rx="1"/><rect x="14" y="13" width="7" height="8" rx="2"/>',
  minus:'<path d="M5 12h14"/>',plus:'<path d="M5 12h14M12 5v14"/>',
  fit:'<path d="M3 9V4a1 1 0 0 1 1-1h5m6 0h5a1 1 0 0 1 1 1v5M3 15v5a1 1 0 0 0 1 1h5m6 0h5a1 1 0 0 0 1-1v-5"/>',
  chevron:'<path d="m9 5 7 7-7 7"/>',
};
const icon = name => `<svg class="icon" viewBox="0 0 24 24" aria-hidden="true">${ICONS[name] || ICONS.tools}</svg>`;
function hydrateIcons(root = document) { root.querySelectorAll('[data-icon]').forEach(element => { element.innerHTML = icon(element.dataset.icon); }); }
const PAGES = [
  ['overview','Обзор','overview','Рабочее пространство','Между вашей идеей и готовым результатом.'],
  ['connections','Подключение','link','Подключение агента','Один мост. Все инструменты вашего компьютера.'],
  ['tools','Инструменты','tools','Возможности агента','Вы определяете, к чему агент получает доступ.'],
  ['tasks','Задачи','tasks','Задачи и операции','Контекст сохраняется. Работа продолжается.'],
  ['gallery','Галерея','image','Галерея артефактов','Референсы, рендеры и результаты — в одном месте.'],
  ['logs','Журнал','terminal','Журнал сервера','Состояние соединений и вызовы инструментов.'],
  ['settings','Настройки','settings','Настройки','Ваше пространство. Ваши правила.'],
  ['help','Помощь','help','От подключения к результату','Короткий путь к осмысленной работе агента.']
];
const PAGE_DESCRIPTIONS = {
  overview:'Запросы, оценка токенов и время работы каждого агента.',
  connections:'Всё для подключения агента к вашему компьютеру.',
  tools:'Выберите агента и доступные ему возможности.',
  tasks:'Сохранённый контекст, прогресс и история операций.',
  gallery:'Изображения, референсы и результаты вашей работы.',
  logs:'События сервера, вызовы инструментов и диагностика.',
  settings:'Рабочая папка, подключения и параметры инструментов.',
  help:'Подключение, первые шаги и инструкции для агента.'
};
const GROUP_ICONS = {tasks:'tasks',artifacts:'image',code:'code',blender:'cube',assets:'spark',desktop:'desktop',browser:'globe'};
const GROUPS = { tasks:'Контекст и задачи', artifacts:'Изображения и референсы', code:'Файлы, Git и терминал', blender:'Сцена и рендер Blender', assets:'3D-ассеты и генерация', desktop:'Рабочий стол', browser:'Браузер и визуализации' };
const PROFILES = { blender:['tasks','artifacts','blender','assets'], code:['tasks','artifacts','code','browser'], full:Object.keys(GROUPS), custom:Object.keys(GROUPS) };
const PROFILE_NAMES = { blender:'Только Blender', code:'Код и браузер', full:'Полный доступ', custom:'Своя конфигурация' };
const TUNNELS = { none:'Локально', tailscale:'Tailscale', cloudflare:'Cloudflare', ngrok:'ngrok', auto:'Автоматически' };
const STATUS = { active:'В работе', running:'Выполняется', queued:'В очереди', complete:'Готово', done:'Готово', failed:'Ошибка', paused:'Пауза', waiting:'Ожидает', cancelled:'Отменено', interrupted:'Прервано', cancelling:'Останавливается' };
const PURPOSE = { render:'Рендер камеры', viewport:'Вид сцены', multiview:'Несколько видов', reference:'Референс', browser:'Снимок браузера', visualization:'Визуализация', desktop:'Рабочий стол', vision_probe:'Проверка зрения', job_result:'Результат задания' };
function statusTone(status) {
  return ['complete','done','passed'].includes(status)?'success':['failed','interrupted','cancelled'].includes(status)?'error':['paused','waiting','cancelling'].includes(status)?'warning':'neutral';
}
const statusBadge = status => `<span class="record-status ${statusTone(status)}"><span class="signal-dot" aria-hidden="true"></span>${escape(STATUS[status]||status||'Сохранено')}</span>`;
const RU_TOOLS = {
  start_task:'Создать задачу, сохранить критерии и план', get_task_context:'Восстановить контекст и результаты задачи',
  update_task_context:'Сохранить прогресс, решения и следующий шаг', list_tasks:'Найти сохранённые задачи',
  get_agent_instructions:'Получить инструкции для агента', record_task_check:'Записать проверку критерия и доказательства',
  get_task_review:'Получить следующий шаг и задание критической проверки', record_task_review:'Сохранить критическую проверку и найденные недостатки',
  start_job:'Запустить долгую операцию в фоне', get_job_status:'Проверить состояние фонового задания', get_job_result:'Получить результат задания',
  cancel_job:'Отменить очередь или остановить терминал', list_jobs:'Посмотреть историю фоновых заданий',
  view_artifact:'Посмотреть изображение, увеличить или обрезать', list_artifacts:'Найти результаты и референсы',
  register_reference:'Импортировать референс по ссылке или из файла', get_vision_probe:'Проверить, получает ли модель картинки',
  get_artifact_link:'Создать временную ссылку на изображение', create_visualization:'Сохранить HTML или SVG визуализацию',
  get_blender_context:'Проверить версию, объекты, материалы и сцену', execute_blender_code:'Выполнить Python в Blender с контрольной точкой',
  get_scene_info:'Прочитать сведения о сцене', get_object_info:'Посмотреть свойства объекта', get_blender_status:'Проверить подключение к аддону Blender',
  focus_object:'Сфокусировать вид на объекте', get_viewport_screenshot:'Получить снимок вида сцены', get_multiview_screenshot:'Снять сцену с разных сторон',
  render_preview:'Получить настоящий рендер камеры', validate_scene:'Проверить геометрию, размеры и материалы',
  create_checkpoint:'Сохранить контрольную точку сцены', list_checkpoints:'Найти контрольные точки', restore_checkpoint:'Восстановить контрольную точку', get_operation_status:'Проверить операцию перед повтором',
  run_command:'Выполнить команду и получить код выхода', read_file:'Прочитать файл по строкам', read_files:'Прочитать файлы с SHA-256 и пагинацией',
  write_file:'Записать файл', edit_file:'Заменить точный фрагмент текста', apply_edits:'Применить правки с проверкой SHA и откатом',
  list_directory:'Посмотреть содержимое папки', find_files:'Найти файлы по маске', grep_search:'Найти текст в файлах', search_code:'Поиск по проекту с контекстом',
  get_file_info:'Прочитать свойства файла', manage_file:'Скопировать, переместить или удалить файл', get_system_info:'Прочитать сведения о системе',
  get_project_context:'Собрать структуру и контекст проекта', get_project_instructions:'Прочитать инструкции проекта для файла',
  inspect_code:'Найти определения, ссылки и ошибки в коде', get_code_analysis_status:'Проверить движки анализа Python и TypeScript',
  git_status:'Проверить ветку и изменённые файлы', git_diff:'Посмотреть изменения в Git', view_image:'Посмотреть изображение с диска', view_images:'Посмотреть несколько изображений',
  browser_navigate:'Открыть сайт или артефакт', browser_read:'Прочитать текст и ссылки страницы', browser_screenshot:'Получить снимок браузера',
  browser_interact:'Нажать элемент или заполнить поле', browser_evaluate:'Проверить DOM и выполнить JavaScript', browser_sessions:'Управлять сессиями браузера', get_browser_status:'Проверить установку и запуск Chromium',
  list_windows:'Найти окно по заголовку и PID', focus_window:'Активировать окно', capture_desktop:'Получить снимок экрана', desktop_click:'Нажать в точке экрана',
  desktop_type:'Ввести текст в окно', desktop_hotkey:'Нажать сочетание клавиш', list_processes:'Посмотреть процессы и память', terminate_process:'Завершить процесс по PID'
};
const state = { connectionProfile:'default', settingsAgent:'default', toolsAgent:'default', page:'overview', config:null, draft:null, info:null, live:null, tools:[], kind:'task', records:[], selected:null, gallery:[],
  recordQuery:'', recordFilter:'all', toolQuery:'', toolGroup:'all', logQuery:'', logFilter:'all', logText:'', showToken:false, rawRecord:false,
  galleryQuery:'', galleryPurpose:'all', gallerySort:'newest', galleryView:'masonry' };
let polling = false, renderSignature = '', toastTimer, paletteIndex = 0, paletteActions = [], modalResolve = null;
let pageRequest = 0, pageAnimationTimer, pendingPageRead = null;
let gallerySignature='', nextOverviewGalleryRefresh=0;
let galleryAnimationTimer, overviewLayout = '';
const preview={id:null,record:null,items:[],request:0,zoom:1,x:0,y:0,drag:null};
const canonical = config => JSON.stringify({ ...config, enabled_groups:[...config.enabled_groups].sort(), disabled_tools:[...config.disabled_tools].sort() });
const dirty = () => state.config && canonical(state.config) !== canonical(state.draft);
const activeConfig = () => state.live?.config || state.config;
// Agent 1 keeps its settings at the top level of the config (id "default") for history and OAuth compatibility;
// the interface shows every agent the same way.
const AGENT_KEYS = { name:'agent_name', enabled:'agent_enabled', token:'bearer_token' };
function agents(config = state.draft) {
  if (!config) return [];
  return [{ id:'default', name:config.agent_name || 'Агент 1', token:config.bearer_token, enabled:config.agent_enabled !== false, model:config.model,
    workspace:config.workspace, access_mode:config.access_mode, blender_host:config.blender_host, blender_port:config.blender_port }, ...(config.agent_profiles || [])];
}
function findAgent(id, config = state.draft) { const list = agents(config); return list.find(agent => agent.id === id) || list[0]; }
const agentNumber = (id, config = state.draft) => agents(config).findIndex(agent => agent.id === id) + 1;
function agentLabel(agent, number) { const title = `Агент ${number}`; return agent.name && agent.name.trim() !== title ? `${title} · ${agent.name}` : title; }
function setAgentField(id, field, value) {
  if (id === 'default') { state.draft[AGENT_KEYS[field] || field] = value; return; }
  const profile = state.draft.agent_profiles.find(p => p.id === id); if (profile) profile[field] = value;
}
const normalPath = path => String(path || '').trim().replace(/\//g, '\\').replace(/\\+$/, '').toLowerCase();
const folderName = path => String(path || '').split(/[\\/]/).filter(Boolean).pop() || '—';
const isOnline = () => Boolean(state.live?.running && state.live.runtime.status === 'online');
const baseURL = () => (state.live?.runtime.public_url || `http://127.0.0.1:${activeConfig().port}`);
const btn = (text, action, type = '', symbol = null, attributes = '') => `<button class="btn ${type}" data-action="${action}" ${attributes}>${symbol ? icon(symbol) : ''}${text}</button>`;
const empty = (title, description, symbol='tasks') => `<div class="empty-state">${icon(symbol)}<h3>${title}</h3><p>${description}</p></div>`;
const select = (field, options, value, attributes='') => `<select data-field="${field}" ${attributes}>${Object.entries(options).map(([key,text]) => `<option value="${escape(key)}" ${String(value)===key?'selected':''}>${escape(text)}</option>`).join('')}</select>`;
const input = (field, label, type='text', attributes='') => `<label><span class="field-label">${label}</span><input class="input" data-field="${field}" type="${type}" value="${escape(state.draft[field])}" ${attributes}></label>`;
const toggle = (field, checked, disabled=false, attributes='') => `<label class="switch"><input type="checkbox" data-field="${field}" ${checked?'checked':''} ${disabled?'disabled':''} ${attributes}><span class="switch-track"></span></label>`;
const switchRow = (field, title, description) => `<div class="switch-row"><div><strong>${title}</strong><small>${description}</small></div>${toggle(field,state.draft[field],false,`aria-label="${escape(title)}"`)}</div>`;
function timeAgo(value) {
  const minutes = Math.max(0, Math.floor((Date.now()-new Date(value).getTime())/60000));
  if (!Number.isFinite(minutes)) return '';
  return minutes < 1 ? 'только что' : minutes < 60 ? `${minutes} мин` : minutes < 1440 ? `${Math.floor(minutes/60)} ч` : `${Math.floor(minutes/1440)} дн`;
}
function date(value) { try { return new Date(value).toLocaleString('ru-RU'); } catch { return value || ''; } }
function toast(text, error=false) { $('#toast').textContent=text; $('#toast').classList.toggle('error', error); $('#toast').hidden=false; window.AgentBoxMotion?.feedback($('#toast'),error); clearTimeout(toastTimer); toastTimer=setTimeout(() => $('#toast').hidden=true,6500); }
async function perform(callback, element=null) {
  if(element?.dataset.pending)return null;
  let timer;
  if(element) {
    element.dataset.pending='true';
    timer=setTimeout(()=>{if(element.isConnected){element.classList.add('is-busy');element.setAttribute('aria-busy','true');}},160);
  }
  try { return await callback(); } catch(error) { toast(error.message, true); return null; }
  finally {
    clearTimeout(timer);
    if(element){delete element.dataset.pending;element.classList.remove('is-busy');element.removeAttribute('aria-busy');}
  }
}
function setTheme(theme, persist=true) {
  const selected=theme==='light'?'light':'dark';
  document.documentElement.dataset.theme=selected;
  const button=$('#theme-toggle');
  if(button){const label=selected==='dark'?'Включить светлую тему':'Включить тёмную тему';button.innerHTML=icon(selected==='dark'?'sun':'moon');button.setAttribute('aria-label',label);button.title=label;}
  if(persist){try{localStorage.setItem('agentbox-theme',selected);}catch{}}
}
async function switchTheme(button) {
  const theme=document.documentElement.dataset.theme==='light'?'dark':'light';
  if(!document.startViewTransition){setTheme(theme);return;}
  const rect=button.getBoundingClientRect(), x=rect.left+rect.width/2, y=rect.top+rect.height/2;
  const root=document.documentElement;
  root.style.setProperty('--theme-x',`${x}px`);root.style.setProperty('--theme-y',`${y}px`);
  root.style.setProperty('--theme-radius',`${Math.hypot(Math.max(x,window.innerWidth-x),Math.max(y,window.innerHeight-y))}px`);
  await document.startViewTransition(()=>setTheme(theme)).finished;
}
function updateNavigation() {
  const navigation=$('#navigation'), active=navigation?.querySelector('.nav-item.active');
  if(!active)return;
  navigation.style.setProperty('--nav-y',`${active.offsetTop}px`);
  navigation.style.setProperty('--nav-height',`${active.offsetHeight}px`);
}
function setSidebar(compact,persist=true) {
  document.documentElement.dataset.sidebar=compact?'compact':'expanded';
  const button=$('#sidebar-toggle'),label=compact?'Развернуть меню':'Свернуть меню';
  button.setAttribute('aria-expanded',String(!compact));button.setAttribute('aria-label',label);button.title=label;
  if(persist){try{localStorage.setItem('agentbox-sidebar',compact?'compact':'expanded');}catch{}}
  requestAnimationFrame(updateNavigation);
}
function markDirty() { void api.unsaved(dirty() ? state.draft : null); updateSaveBar(); }
function updateSaveBar() { document.querySelectorAll('.save-bar').forEach(bar => { bar.hidden=!dirty();bar.querySelector('[data-action="save"]').disabled=!dirty(); });const tray=$('#save-tray');if(tray)tray.hidden=!dirty()||!tray.querySelector?.('.save-bar'); }
function pendingRestart() {
  if (!state.live?.running) return false;
  const withoutWorkspaces = config => ({ ...config, workspace: '', agent_profiles: (config.agent_profiles||[]).map(p=>({...p,workspace:''})) });
  return JSON.stringify(withoutWorkspaces(state.config)) !== JSON.stringify(withoutWorkspaces(activeConfig()));
}
function saveBar() { return `<div class="save-bar" ${dirty()?'':'hidden'}><span><span data-dirty-label>Есть изменения</span><small>${state.live?.running?'Папки — сразу; остальные настройки — после перезапуска':'Сохраните, чтобы применить'}</small></span><div class="save-actions">${btn('Сбросить','discard','ghost')}${btn('Сохранить','save','primary','check',dirty()?'':'disabled')}</div></div>`; }
async function save() {
  state.config=await api.saveConfig(state.draft); state.draft=structuredClone(state.config); markDirty();
  await refresh();
  toast(pendingRestart()?'Папки применены. Остальные изменения — после перезапуска сервера.':state.live?.running?'Настройки сохранены. Рабочие папки применены сразу.':'Настройки сохранены');
}
function discard() { state.draft=structuredClone(state.config); markDirty(); renderPage(); }
async function askUnsaved() {
  $('#modal').innerHTML=`<div class="modal-body"><h2>Сохранить изменения?</h2><p>В настройках или доступе есть несохранённые изменения.</p><div class="modal-actions">${btn('Отмена','modal-cancel','ghost')}${btn('Не сохранять','modal-discard','ghost')}${btn('Сохранить','modal-save','primary')}</div></div>`;
  $('#modal').showModal(); return new Promise(resolve => { modalResolve=resolve; });
}
function resolveModal(value) { preview.request++;preview.id=null;preview.record=null;preview.drag=null;$('#modal').close();$('#modal').classList.remove('artifact-dialog');$('#modal').removeAttribute('aria-label');if(modalResolve){modalResolve(value);modalResolve=null;} }
async function navigate(page, bypass=false) {
  if (!PAGES.some(p=>p[0]===page)) return;
  if (!bypass && dirty() && state.page!==page) {
    const answer=await askUnsaved(); if(answer==='cancel')return;
    if(answer==='save') { try { await save(); } catch(error) { toast(error.message,true); return; } }
    else discard();
  }
  state.page=page; renderSignature=''; state.selected=null;
  const item=PAGES.find(p=>p[0]===page);
  $('#page-title').textContent=item[1];
  $('#page-description').textContent=PAGE_DESCRIPTIONS[page];
  document.querySelectorAll('.nav-item').forEach(element=>{element.classList.toggle('active',element.dataset.page===page);element.setAttribute('aria-current',element.dataset.page===page?'page':'false');});
  updateNavigation();
  renderPage(); animatePage(); $('main').scrollTop=0;
  await refreshPage();
}
function topology() {
  const config=activeConfig(); const groups=[...new Set(agents(config).filter(agent=>agent.enabled).flatMap(agent=>PROFILES[agent.access_mode]||[]))].filter(g=>config.enabled_groups.includes(g));
  return `<div class="topology ${isOnline()?'online':''}" role="group" aria-label="Возможности агента"><div class="topology-canvas"><svg viewBox="0 0 400 230" aria-hidden="true"><defs><linearGradient id="tp-grad" gradientUnits="userSpaceOnUse" x1="60" y1="20" x2="340" y2="210"><stop offset="0" stop-color="#5eead4"/><stop offset=".55" stop-color="#38bdf8"/><stop offset="1" stop-color="#fbbf24"/></linearGradient><radialGradient id="tp-glow"><stop offset="0" stop-color="#5eead4" stop-opacity=".55"/><stop offset=".6" stop-color="#5eead4" stop-opacity=".16"/><stop offset="1" stop-color="#5eead4" stop-opacity="0"/></radialGradient></defs><circle class="orbit" cx="190" cy="115" r="71"/><circle class="orbit" cx="190" cy="115" r="91"/><circle class="orbit-accent" cx="190" cy="115" r="91"/><circle class="orbit-dot" cx="257" cy="54" r="3"/><circle class="orbit-dot" cx="123" cy="177" r="2"/><path class="link" d="M76 115H151M229 115C260 115 271 48 302 48M229 115H302M229 115C260 115 271 182 302 182"/><circle class="core-glow" cx="190" cy="115" r="49"/><image class="core-logo" href="logo.svg" x="151" y="76" width="78" height="78"/></svg><span class="agent-node">Агент</span>${[['blender','Blender','cube'],['code','Код','code'],['browser','Браузер','globe']].map(([group,name,symbol],index)=>`<button class="topology-node node-${index} ${groups.includes(group)?'':'unavailable'}" data-action="capability" data-group="${group}" title="${escape(GROUPS[group])}${groups.includes(group)?'':' · группа выключена'}" aria-label="Открыть инструменты: ${escape(GROUPS[group])}">${icon(symbol)}${name}</button>`).join('')}</div></div>`;
}
const MODELS={'opus-5.5':'Opus 5.5','sonnet-5.5':'Sonnet 5.5'};
function durationLabel(seconds=0) {
  const value=Math.floor(seconds);
  return value>=3600?`${Math.floor(value/3600)} ч ${Math.floor(value%3600/60)} мин`:value>=60?`${Math.floor(value/60)} мин ${value%60} с`:`${value} с`;
}
const numberLabel=value=>Number(value||0).toLocaleString('ru-RU');
const counter=(key,value,format='number')=>`<span data-counter-key="${escape(key)}" data-counter-value="${Number(value)||0}" data-counter-format="${format}" aria-live="off">${format==='duration'?durationLabel(value):format==='tokens'?'≈ '+numberLabel(value):numberLabel(value)}</span>`;
const usageLayout=()=>JSON.stringify((state.live?.usage?.profiles||[]).map(p=>[p.profile_id,p.name,p.model,p.enabled,(p.daily||[]).map(day=>day.date)]));
function updateOverview() {
  if(!$('.usage-intro')||overviewLayout!==usageLayout()){renderPage();return;}
  // Keep live cards, their animation state and scroll position when a counter changes.
  const template=document.createElement('template');template.innerHTML=overview();
  const next=template.content, content=$('#content');
  const counters=new Map([...content.querySelectorAll('[data-counter-key]')].map(node=>[node.dataset.counterKey,node]));
  for(const source of next.querySelectorAll('[data-counter-key]')) {
    const target=counters.get(source.dataset.counterKey);if(target)target.dataset.counterValue=source.dataset.counterValue;
  }
  for(const source of next.querySelectorAll('[data-stat-detail]')) {
    const target=content.querySelector(`[data-stat-detail="${source.dataset.statDetail}"]`);if(target&&target.textContent!==source.textContent)target.textContent=source.textContent;
  }
  const bars=content.querySelectorAll('[data-bar-height]');
  next.querySelectorAll('[data-bar-height]').forEach((source,index)=>{if(bars[index])bars[index].dataset.barHeight=source.dataset.barHeight;});
  const meters=content.querySelectorAll('[data-meter]');
  next.querySelectorAll('[data-meter]').forEach((source,index)=>{if(meters[index])meters[index].dataset.meter=source.dataset.meter;});
  content.querySelector('.topology')?.classList.toggle('online',isOnline());
  const status=next.querySelector('.usage-intro .status-pill'), current=content.querySelector('.usage-intro .status-pill');
  if(current.outerHTML!==status.outerHTML)current.replaceWith(status);
  window.AgentBoxMotion?.mount(content);
}
function overview() {
  const usage=state.live?.usage||{total:{},profiles:[]}, total=usage.total;
  const dates=usage.profiles[0]?.daily||[], maximum=Math.max(1,...dates.map((day,i)=>usage.profiles.reduce((sum,p)=>sum+(p.daily[i]?.requests||0),0)));
  const models=Object.keys(MODELS).map(model=>({model,requests:usage.profiles.reduce((sum,p)=>sum+(p.models[model]?.requests||0),0),tokens:usage.profiles.reduce((sum,p)=>sum+(p.models[model]?.tokens||0),0)}));
  const modelTotal=models.reduce((sum,model)=>sum+model.requests,0);
  return `<div class="usage-intro"><div class="hero-copy"><p class="eyebrow">статистика агентов</p><h2>Работа в цифрах</h2><p class="section-description">Вызовы, объём обмена и время работы AgentBox.</p><div class="hero-actions"><span class="status-pill ${isOnline()?'online':''}"><span class="signal-dot ${isOnline()?'online':''}"></span>${isOnline()?'Принимает запросы':state.live?.running?'Запускается':'Сервер выключен'}</span>${btn('Как подключить','navigate-connections','ghost','arrow')}</div></div>${topology()}</div>
  <div class="metrics usage-metrics">${[
    ['Запросы',counter('total-requests',total.requests),'Вызовы MCP-инструментов','tools'],
    ['Токены MCP',counter('total-tokens',(total.input_tokens||0)+(total.output_tokens||0),'tokens'),`Вход ≈ ${numberLabel(total.input_tokens)} · выход ≈ ${numberLabel(total.output_tokens)}`,'code'],
    ['Время работы',counter('total-busy',total.busy_seconds,'duration'),'Без простоя и двойного счёта параллельных задач','clock'],
    ['Выполняется',counter('total-active',total.active_calls),`Ошибок за всё время: ${numberLabel(total.errors)}`,'activity']
  ].map(([label,value,description,symbol],index)=>`<div class="metric-card tone-${index}"><span class="metric-top"><span class="metric-label">${label}</span>${icon(symbol)}</span><span class="metric-value">${value}</span><span class="metric-description" data-stat-detail="metric-${index}">${description}</span></div>`).join('')}</div>
  <div class="page-grid"><div class="panel"><div class="panel-head"><h3>Запросы за 7 дней</h3><span class="panel-hint">UTC</span></div><div class="usage-chart" role="img" aria-label="Вызовы инструментов за последние 7 дней">${dates.map((day,i)=>{const count=usage.profiles.reduce((sum,p)=>sum+(p.daily[i]?.requests||0),0);return `<div class="usage-day">${counter('day-'+day.date,count)}<div class="usage-bar-track"><div class="usage-bar" data-bar-height="${Math.max(2,count/maximum*100)}"></div></div><small>${escape(day.date.slice(5).split('-').reverse().join('.'))}</small></div>`;}).join('')||'<p class="section-description">Статистика появится после первых запросов.</p>'}</div></div>
  <div class="panel"><h3>По моделям</h3>${models.map(model=>`<div class="usage-model"><strong>${MODELS[model.model]}</strong><span>${counter(model.model+'-requests',model.requests)} запросов</span><span class="mono">${counter(model.model+'-tokens',model.tokens,'tokens')} токенов MCP</span><div class="meter"><i data-meter="${modelTotal?model.requests/modelTotal*100:0}"></i></div></div>`).join('')}<p class="section-description">Модель задаётся в карточке агента в настройках. AgentBox не получает её название от внешнего сервиса.</p></div></div>
  <div class="panel usage-profiles"><div class="panel-head"><h3>Агенты</h3><span class="panel-hint">За всё время</span></div><div class="usage-profile-list">${usage.profiles.map(p=>`<div class="usage-profile"><div><strong>${escape(p.name)}</strong><small>${MODELS[p.model]}${p.enabled?'':' · отключён'}</small></div><div><strong>${counter(p.profile_id+'-requests',p.requests)}</strong><small>запросов</small></div><div><strong>${counter(p.profile_id+'-tokens',(p.input_tokens||0)+(p.output_tokens||0),'tokens')}</strong><small>токенов MCP</small></div><div><strong>${counter(p.profile_id+'-busy',p.busy_seconds,'duration')}</strong><small>время работы</small></div></div>`).join('')}</div></div>
  <p class="usage-note">Токены — оценка только текста запросов и ответов MCP: переписка модели, рассуждения и изображения не входят. Время — выполнение инструментов и фоновых заданий (ожидание ответа входит, простой между запросами — нет; параллельные интервалы объединяются). Счётчики ведутся с установки обновления.</p>`;
}
function connectionConfig() {
  const config=activeConfig(), list=agents(config), enabled=list.filter(agent=>agent.enabled);
  const agent=enabled.find(item=>item.id===state.connectionProfile)||enabled[0]||list[0];
  return {...config,...agent,bearer_token:agent.token};
}
function selectedAgent() { return findAgent(state.settingsAgent); }
function agentTabs() {
  const current=selectedAgent();
  return agents().map((agent,index)=>{const active=agent.id===current.id;return `<button class="agent-tab ${active?'active':''}" role="tab" id="agent-tab-${escape(agent.id)}" aria-selected="${active}" aria-controls="agent-editor" tabindex="${active?0:-1}" data-action="agent-tab" data-agent-id="${escape(agent.id)}"><span class="agent-number" aria-hidden="true">${index+1}</span><span class="agent-tab-text"><strong>${escape(agent.name||`Агент ${index+1}`)}</strong><small>${escape(folderName(agent.workspace))} · ${escape(PROFILE_NAMES[agent.access_mode]||'')}</small></span><span class="agent-state ${agent.enabled?'on':''}" title="${agent.enabled?'Включён':'Выключен'}" aria-label="${agent.enabled?'Включён':'Выключен'}"></span></button>`;}).join('');
}
function folderHint(agent) {
  const list=agents(), shared=list.filter(other=>other.id!==agent.id&&normalPath(other.workspace)&&normalPath(other.workspace)===normalPath(agent.workspace));
  const offers=list.filter(other=>other.id!==agent.id&&normalPath(other.workspace)&&normalPath(other.workspace)!==normalPath(agent.workspace)).slice(0,3);
  return `<span>Отсюда считаются относительные пути и запускаются команды; файлы в других местах агент открывает по полному пути. Меняется сразу после сохранения, даже когда сервер запущен. Несколько агентов могут работать в одной папке.</span>${shared.length?`<span class="agent-chip">${icon('folder')}Общая с ${shared.map(other=>'агентом '+(list.indexOf(other)+1)).join(', ')}</span>`:''}${offers.map(other=>`<button class="subtle" data-action="share-folder" data-agent-id="${escape(agent.id)}" data-source-id="${escape(other.id)}" title="${escape(other.workspace)}">${icon('folder')}Папка агента ${list.indexOf(other)+1}</button>`).join('')}`;
}
function agentStatus(agent) {
  if(!state.live?.running)return '';
  const running=agents(activeConfig()).find(item=>item.id===agent.id);
  if(!running)return '<span class="agent-chip warning">Подключится после перезапуска</span>';
  if(running.enabled!==agent.enabled)return `<span class="agent-chip warning">${agent.enabled?'Включится':'Выключится'} после перезапуска</span>`;
  return running.enabled?'<span class="agent-chip">Принимает запросы</span>':'<span class="agent-chip muted">Выключен</span>';
}
function agentEditor() {
  const agent=selectedAgent(), number=agentNumber(agent.id), id=escape(agent.id);
  const attributes=key=>`data-agent-id="${id}" data-agent-field="${key}"`;
  const field=(key,label,type='text',extra='')=>`<label><span class="field-label">${label}</span><input class="input" ${attributes(key)} type="${type}" value="${escape(agent[key])}" ${extra}></label>`;
  const choice=(key,label,options)=>`<label><span class="field-label">${label}</span><select class="input" ${attributes(key)}>${Object.entries(options).map(([value,text])=>`<option value="${escape(value)}" ${agent[key]===value?'selected':''}>${escape(text)}</option>`).join('')}</select></label>`;
  const onlyEnabled=agent.enabled&&agents().filter(item=>item.enabled).length===1;
  return `<div class="agent-profile-editor" id="agent-editor" role="tabpanel" aria-labelledby="agent-tab-${id}" data-agent-editor="${id}">
    <div class="agent-profile-heading"><span class="agent-badge" aria-hidden="true">${number}</span><div><strong>Агент ${number}</strong><small>Свои токен, доступ, задачи, история и браузер</small></div>${agentStatus(agent)}</div>
    <div class="field-grid"><div class="span-all"><span class="field-label">Рабочая папка</span><div class="input-row"><input class="input" ${attributes('workspace')} value="${escape(agent.workspace)}" aria-label="Рабочая папка агента ${number}">${btn('Выбрать','chooseWorkspace','ghost','folder',`data-agent-id="${id}"`)}<button class="icon-button" data-action="openWorkspace" data-agent-id="${id}" aria-label="Открыть папку агента ${number}" title="Открыть сохранённую папку">${icon('upRight')}</button></div><div class="field-hint" id="agent-folder-hint">${folderHint(agent)}</div></div>
    ${field('name','Название','text','maxlength="80"')}${choice('access_mode','Доступ',PROFILE_NAMES)}${choice('model','Модель для статистики',MODELS)}${field('blender_host','Адрес Blender')}${field('blender_port','Порт Blender','number','min="1" max="65535"')}</div>
    <div class="agent-profile-footer"><label class="agent-enable" title="${onlyEnabled?'Должен оставаться включённым хотя бы один агент':''}"><input type="checkbox" ${attributes('enabled')} ${agent.enabled?'checked':''} ${onlyEnabled?'disabled':''}>Агент включён</label><div class="agent-actions">${btn('Проверить Blender','probeBlender','ghost','cube',`data-agent-id="${id}"`)}${btn('Обновить токен','rotate-agent-token','ghost','shield',`data-agent-id="${id}"`)}</div></div></div>`;
}
function agentsPanel() {
  return `<div class="panel agent-profiles-panel"><div class="panel-head"><div class="agent-panel-title"><h3>Агенты</h3><p class="section-description">Адрес MCP общий, у каждого агента свой токен. Выберите агента, чтобы настроить его папку, доступ и Blender.</p></div>${btn('Добавить агента','add-profile','ghost','plus')}</div><div class="agent-tabs" id="agent-tabs" role="tablist" aria-label="Агенты">${agentTabs()}</div>${agentEditor()}<p class="section-description">Полный доступ можно включить всем агентам. Экран Windows общий: команды мыши и клавиатуры выполняются по очереди. Для отдельных сцен Blender нужны разные экземпляры и порты аддона, например 9876 и 9877.</p></div>`;
}
function refreshAgentSummary() {
  const tabs=$('#agent-tabs');if(tabs)tabs.innerHTML=agentTabs();
  const hint=$('#agent-folder-hint');if(hint)hint.innerHTML=folderHint(selectedAgent());
}
function artifactTitle(record) { return record.title||record.name||PURPOSE[record.purpose]||record.purpose||'Артефакт'; }
function recentArtifacts() {
  const records=state.gallery.filter(record=>record.thumbnail).slice(0,4);
  return records.length?`<div class="recent-grid">${records.map(record=>`<button class="recent-artifact" data-action="artifact" data-id="${escape(record.id)}" aria-label="Открыть: ${escape(artifactTitle(record))}"><img src="${escape(record.thumbnail)}" alt="${escape(artifactTitle(record))}" loading="lazy"><span>${escape(artifactTitle(record))}${icon('upRight')}</span></button>`).join('')}</div>`:`<div class="results-empty">${icon('image')}<p>Здесь появятся ваши результаты</p><button class="subtle" data-page="gallery">Открыть галерею ${icon('arrow')}</button></div>`;
}
function connections() {
  const config=connectionConfig(), all=activeConfig();
  return `<div class="panel profile-bar"><div><h3>Агент</h3><p class="section-description">Адрес одинаковый, у каждого агента свой токен — через OAuth или заголовок Authorization.</p></div><select class="input" data-field="connection-profile" aria-label="Агент для подключения">${agents(all).map((agent,index)=>agent.enabled?`<option value="${escape(agent.id)}" ${agent.id===config.id?'selected':''}>${escape(agentLabel(agent,index+1))}</option>`:'').join('')}</select></div><div class="page-grid"><div class="stack"><div class="panel connection-card">${[['mcp','Streamable HTTP','Адрес для вашего MCP-клиента','РЕКОМЕНДУЕТСЯ'],['sse','Совместимый SSE','Для клиентов с SSE-транспортом','']].map(([endpoint,title,description,badge])=>`<div class="endpoint-row"><div class="panel-head"><div class="protocol-title"><div class="protocol-icon">${icon('link')}</div><div><h3>${title}</h3><small>${description}</small></div></div>${badge?`<span class="label-chip">${badge}</span>`:''}</div><div class="input-row"><input class="input mono" readonly value="${escape(baseURL())}/${endpoint}" aria-label="Ссылка ${title}">${btn('Копировать','copy-endpoint','ghost','copy',`data-endpoint="${endpoint}"`)}</div></div>`).join('')}</div>
  <div class="panel"><div class="panel-head"><h3>Авторизация</h3>${icon('shield')}</div><p class="section-description">Введите этот токен на странице входа OAuth или в поле Bearer token / API key вашего клиента.</p><div class="input-row"><input class="input mono" readonly type="${state.showToken?'text':'password'}" value="${escape(config.bearer_token)}" aria-label="Токен доступа"><button class="icon-button" data-action="show-token" aria-label="${state.showToken?'Скрыть':'Показать'} токен">${icon('eye')}</button>${btn('Копировать','copy-token','ghost','copy')}</div><h4>Для сервисов с заголовками (Headers / JSON)</h4><p class="section-description">Если клиент просит Server URL и Headers (например, Nomic, Hoplite, Cursor): вставьте адрес /mcp выше, в Header — Authorization, в Value — значение ниже. Также принимаются X-API-Key и просто токен без слова Bearer.</p><div class="stack"><div><span class="field-label">Заголовок (Header)</span><div class="input-row"><input class="input mono" readonly value="Authorization" aria-label="Заголовок авторизации">${btn('Копировать','copy-auth-header','ghost','copy')}</div></div><div><span class="field-label">Значение (Value)</span><div class="input-row"><input class="input mono" readonly type="${state.showToken?'text':'password'}" value="Bearer ${escape(config.bearer_token)}" aria-label="Значение заголовка Authorization">${btn('Копировать','copy-auth-value','ghost','copy')}</div></div></div><div class="panel-actions">${btn('Конфигурация JSON','copy-json','ghost','code')}</div><p class="token-note">Токен хранится локально. Значение заголовка и JSON подключения содержат токен — не передавайте их посторонним.</p></div>
  <div class="notice ${!state.live?.runtime.public_url?'amber':''}">${state.live?.runtime.public_url?'Публичная ссылка активна, пока сервер и туннель работают.':state.live?.runtime.tunnel_error?escape(state.live.runtime.tunnel_error):'Локальная ссылка доступна на этом ПК. Для облачного клиента включите туннель в настройках.'}</div></div>
  <div class="stack"><div class="panel"><div class="panel-head"><h3>Подключение в Notion</h3><span class="label-chip">5 ШАГОВ</span></div><ol class="instructions-list"><li>Включите Tailscale Funnel, Cloudflare или ngrok в настройках и запустите сервер.</li><li>Добавьте публичную ссылку /mcp в настройках агента Notion.</li><li>Разрешите доступ, введя токен AgentBox.</li><li>Скопируйте инструкции в инструкции вашего агента.</li><li>Попросите вызвать get_vision_probe и прочитать число на картинке.</li></ol><div class="panel-actions">${btn('Конфигурация JSON','copy-json','primary','code')}${btn('Инструкции','copy-instructions','ghost','copy')}</div></div>${masterPromptPanel()}</div></div>`;
}
function masterPromptPanel() {
  return `<div class="panel"><div class="panel-head"><h3>Мастер-промпт</h3>${btn('Копировать','copy-master-prompt','ghost','copy')}</div><p class="section-description">Добавьте в конец своего задания. Агент выполнит работу, проверит результат и исправит найденные недостатки.</p><pre class="instructions-code">${escape(state.info.master_prompt || '')}</pre><p class="section-description">До трёх циклов ревью. Настройка уровня рассуждения модели остаётся у Notion.</p></div>`;
}
function settings() {
  return `${agentsPanel()}<div class="page-grid"><div class="stack"><div class="panel"><div class="panel-head"><h3><span class="section-number">01</span>Сервер</h3>${icon('settings')}</div><div class="field-grid">${input('port','Порт MCP','number','min="1024" max="65535"')}${input('max_jobs','Фоновых заданий на агента','number','min="1" max="8"')}</div><p class="section-description settings-note">Общие для всех агентов. Применяются после перезапуска сервера.</p></div>
  <div class="panel"><div class="panel-head"><h3><span class="section-number">02</span>Внешнее подключение</h3>${icon('globe')}</div><div class="field-grid"><label class="span-2"><span class="field-label">Способ подключения</span>${select('tunnel',{none:'Локально · без туннеля',tailscale:'Tailscale Funnel · постоянная ссылка',cloudflare:'Cloudflare · временная ссылка',ngrok:'ngrok · свой токен и домен',auto:'Автоматический выбор'},state.draft.tunnel)}</label>${input('ngrok_token','Токен ngrok','password')}${input('ngrok_domain','Домен ngrok','text','placeholder="Необязательно"')}</div>${switchRow('auth_enabled','Требовать авторизацию','OAuth и Bearer-токен для внешнего клиента')}</div></div>
  <div class="stack"><div class="panel"><div class="panel-head"><h3><span class="section-number">03</span>Blender и изображения</h3>${icon('cube')}</div><div class="field-grid">${input('blender_timeout','Таймаут Blender, секунд','number','min="10" max="3600"')}${input('image_size','Размер изображения, px','number','min="256" max="4096"')}<label><span class="field-label">Формат изображения</span>${select('image_format',{png:'PNG',jpeg:'JPEG'},state.draft.image_format)}</label><label><span class="field-label">Передача изображений</span>${select('image_delivery',{auto:'Авто · Notion: ссылки',native:'Нативные MCP-изображения',links:'Временные ссылки',both:'Изображение и ссылка'},state.draft.image_delivery)}</label></div>${switchRow('auto_checkpoint','Копия сцены перед каждым изменением','Выключено: копия .blend только по запросу агента (checkpoint=true)')}${switchRow('blender_safe_viewport','Щадящий режим вьюпорта','Solid и ограничение подразделения во время работы агента')}${input('blender_viewport_subdivision','Подразделение во вьюпорте','number','min="0" max="3"')}<div class="panel-actions">${btn('Установить защиту аддона','install-blender-fix','ghost','shield')}</div><p class="section-description">Адрес и порт Blender задаются у каждого агента. Защита переводит сетевой мост аддона в главный поток Blender; после установки перезапустите Blender.</p></div>
  <div class="panel"><div class="panel-head"><h3><span class="section-number">04</span>Браузер</h3>${icon('globe')}</div><p class="section-description">Chromium для сайтов и снимков страниц.</p>${switchRow('browser_headless','Фоновый режим','Браузер работает без отдельного окна')}<div class="browser-install" id="browser-state">${state.live?.browserInstalled?'Chromium установлен.':'Chromium ещё не установлен.'}</div><div class="panel-actions">${btn(state.live?.installing?'Устанавливается…':'Установить Chromium','installBrowser','ghost','download',state.live?.installing?'disabled':'')}${btn('Папка данных','openData','ghost','folder')}</div></div></div></div>${saveBar()}`;
}
function updateAgentField(element) {
  const field=element.dataset.agentField;
  if(element.type==='radio'&&!element.checked)return;
  setAgentField(element.dataset.agentId,field,element.type==='checkbox'?element.checked:element.type==='number'?(element.value===''?null:Number(element.value)):element.value);
  markDirty();
  if(field==='enabled'&&$('#agent-editor')){selectAgentTab(state.settingsAgent);$('#agent-editor [data-agent-field="enabled"]')?.focus();}
  else if(['name','workspace','access_mode'].includes(field))refreshAgentSummary();
  if(field==='access_mode'&&state.page==='tools')renderPage();
}
function profileCards(wizard=false, agentId='default') {
  const mode=wizard?state.draft.access_mode:findAgent(agentId).access_mode;
  const binding=wizard?'data-field="access_mode"':`data-agent-id="${escape(agentId)}" data-agent-field="access_mode"`;
  return `<div class="profile-grid">${[['blender','cube','Сцена, рендер и 3D-ассеты'],['code','code','Проекты, файлы и браузер'],['full','desktop','Все возможности компьютера'],['custom','settings','Группы на ваш выбор']].map(([name,symbol,description])=>`<label class="profile-option ${mode===name?'selected':''}"><input type="radio" name="${wizard?'wizard-':''}profile" ${binding} value="${name}" ${mode===name?'checked':''}>${icon(symbol)}<strong>${PROFILE_NAMES[name]}</strong><small>${description}</small></label>`).join('')}</div>`;
}
function tools() {
  const agent=findAgent(state.toolsAgent), list=agents();
  return `<div class="panel"><div class="panel-head"><h3>Профиль доступа</h3><select class="input tools-agent" data-field="tools-agent" aria-label="Агент">${list.map((item,index)=>`<option value="${escape(item.id)}" ${item.id===agent.id?'selected':''}>${escape(agentLabel(item,index+1))}</option>`).join('')}</select></div>${profileCards(false,agent.id)}<p class="section-description tools-note">Группы и отдельные инструменты ниже общие: выключенные недоступны ни одному агенту.</p><div class="group-grid">${Object.entries(GROUPS).map(([group,name])=>`<div class="switch-row"><strong class="group-title">${icon(GROUP_ICONS[group])}${name}</strong>${toggle('group',state.draft.enabled_groups.includes(group),!PROFILES[agent.access_mode].includes(group),`data-group="${group}" aria-label="${name}"`)}</div>`).join('')}</div></div><div class="toolbar"><div class="search-field">${icon('search')}<input class="input" id="tool-search" value="${escape(state.toolQuery)}" placeholder="Поиск инструментов…" aria-label="Поиск инструментов"></div>${select('tool-group',{all:'Все группы',...GROUPS},state.toolGroup,'aria-label="Группа инструментов"')}</div><div id="tool-results"></div>${saveBar()}`;
}
function renderToolResults() {
  const groups=PROFILES[findAgent(state.toolsAgent).access_mode].filter(group=>state.draft.enabled_groups.includes(group));
  const words=state.toolQuery.toLowerCase().trim().split(/\s+/).filter(Boolean);
  const list=state.tools.filter(tool=>groups.includes(tool.group) && (state.toolGroup==='all'||state.toolGroup===tool.group)
    && words.every(word=>(tool.name+' '+tool.description+' '+(RU_TOOLS[tool.name] || '')+' '+GROUPS[tool.group]).toLowerCase().includes(word)));
  $('#tool-results').innerHTML=list.length?`<div class="tool-table"><div class="table-header"><span>Инструмент</span><span>Группа</span><span>Описание</span><span>Доступ</span></div>${list.map(tool=>`<div class="tool-row"><span class="tool-name mono">${escape(tool.name)}</span><span class="tool-group">${GROUPS[tool.group]}</span><span class="tool-description">${escape(RU_TOOLS[tool.name] || tool.description)}</span>${toggle('tool',!state.draft.disabled_tools.includes(tool.name),false,`data-tool="${escape(tool.name)}" aria-label="${escape(tool.name)}"`)}</div>`).join('')}</div><p class="list-count">${list.length} инструментов</p>`:empty('Ничего не найдено','Измените запрос, группу или профиль доступа.','search');
}
function tasks() {
  return `<div class="tabs">${[['task','Контекст задач'],['job','Фоновые задания'],['checkpoint','Контрольные точки'],['operation','Операции']].map(([kind,title])=>`<button class="tab ${state.kind===kind?'active':''}" data-action="record-kind" data-kind="${kind}">${title}</button>`).join('')}</div><div class="toolbar"><div class="search-field">${icon('search')}<input class="input" id="record-search" value="${escape(state.recordQuery)}" placeholder="Название, инструмент или ID…" aria-label="Поиск в истории"></div>${select('record-status',{all:'Любой статус',active:'В работе',complete:'Готово',failed:'Требует внимания'},state.recordFilter,'aria-label="Статус записи"')}${btn('Обновить','refresh','ghost','refresh')}</div><div class="history-grid"><div id="record-list" class="history-list"></div><div id="record-detail" class="panel record-detail"></div></div><p class="list-count">Последние 100 записей</p>`;
}
function filteredRecords() {
  const statuses={active:['active','running','queued','cancelling','waiting','paused'],complete:['complete','done'],failed:['failed','cancelled','interrupted']};
  return state.records.filter(record=>(state.recordFilter==='all'||statuses[state.recordFilter].includes(record.status))
    && [record.title,record.tool_name,record.name,record.id,record.brief].join(' ').toLowerCase().includes(state.recordQuery.toLowerCase()));
}
function renderRecords() {
  if (!$('#record-list')) return;
  const records=filteredRecords();
  if (!records.some(record=>record.id===state.selected)) state.selected=records[0]?.id || null;
  $('#record-list').innerHTML=records.length?records.map(record=>`<button class="record-item ${record.id===state.selected?'selected':''}" data-action="record-select" data-id="${escape(record.id)}" aria-pressed="${record.id===state.selected}"><div class="record-title">${escape(record.title||record.tool_name||record.name||'Операция')}</div><div class="record-meta"><span>${escape(record.profile_name||'Агент 1')}</span>${statusBadge(record.status)}<span>${timeAgo(record.updated_at)}</span></div></button>`).join(''):`<div class="history-empty">${icon('tasks')}<span>Нет записей</span></div>`;
  $('#record-detail').innerHTML=state.selected?recordDetail(records.find(record=>record.id===state.selected)):empty(state.recordQuery||state.recordFilter!=='all'?'Ничего не найдено':'Здесь появится история',state.recordQuery||state.recordFilter!=='all'?'Измените поисковый запрос или фильтр статуса.':'Попросите агента начать задачу. Здесь сохранятся её план, прогресс и результаты.');
}
function recordDetail(record) {
  const canCancel=state.kind==='job'&&(record.status==='queued'||record.status==='running'&&record.cancellation_supported);
  const headings={brief:'Задание',requirements:'Критерии результата',plan:'План',completed_steps:'Выполнено',decisions:'Принятые решения',facts:'Факты',next_step:'Следующий шаг',error:'Ошибка',message:'Состояние',source_file:'Исходный проект',path:'Файл',arguments:'Параметры',result:'Результат'};
  return `<div class="panel-head">${statusBadge(record.status)}<button class="subtle" data-action="record-json">${state.rawRecord?'Вернуться к описанию':'JSON'}</button></div><h2>${escape(record.title||record.tool_name||record.name||'Операция')}</h2><div class="record-id"><span>${icon('clock')}${escape(date(record.updated_at))}</span><span class="mono">ID ${escape(record.id)}</span></div><div class="panel-actions record-actions">${btn('Копировать ID','copy-record','ghost','copy')}${canCancel?btn('Отменить задание','cancelJob','danger','stop'):''}</div>${state.rawRecord?`<h4>Исходная запись</h4><pre>${escape(JSON.stringify(record,null,2))}</pre>`:Object.entries(headings).filter(([key])=>record[key]!==undefined && record[key]!==null && record[key]!=='' && !(Array.isArray(record[key])&&!record[key].length)).map(([key,title])=>`<h4>${title}</h4>${Array.isArray(record[key])?`<ul>${record[key].map(value=>`<li>${escape(typeof value==='object'?JSON.stringify(value):value)}</li>`).join('')}</ul>`:typeof record[key]==='object'?`<pre>${escape(JSON.stringify(record[key],null,2).slice(0,24000))}</pre>`:`<p>${escape(record[key])}</p>`}`).join('')+(record.criteria?.length?`<h4>Проверки результата</h4>${record.criteria.map(criterion=>`<div class="record-check ${criterion.status==='failed'?'failed':''}">${icon(criterion.status==='passed'?'check':criterion.status==='failed'?'x':'clock')}<span>${escape(criterion.requirement||criterion.text||criterion.description||criterion.title||criterion.id)}${criterion.stale?' · требуется повторная проверка':''}</span></div>`).join('')}`:'')+qualityReviewDetail(record)}`;
}
function qualityReviewDetail(record) {
  if(record.quality_mode!=='thorough')return '';
  const review=record.quality_review;
  return `<h4>Критическая проверка · ${escape(record.review_count||0)} / 3</h4><p>${review?escape(review.summary):'Агент ещё не сохранил отдельное ревью результата.'}</p>${review?`<p class="section-description">Последнее сохранённое ревью: ${review.status==='passed'?'пройдено':'требует исправления'} · ${escape(date(review.checked_at))}. Актуальность источников проверяется MCP при продолжении задачи.</p>${(review.inspections||[]).map(check=>`<div class="record-check ${check.result==='failed'?'failed':''}">${icon(check.result==='passed'?'check':check.result==='failed'?'x':'clock')}<span>${escape(check.challenge)}<br>${escape(check.observation)}</span></div>`).join('')}`:''}`;
}
function gallery() {
  return `<div class="toolbar gallery-toolbar"><div class="search-field">${icon('search')}<input class="input" id="gallery-search" value="${escape(state.galleryQuery)}" placeholder="Поиск артефактов…" aria-label="Поиск артефактов"></div>${select('gallery-purpose',{all:'Все типы',...PURPOSE},state.galleryPurpose,'aria-label="Тип артефакта"')}${select('gallery-sort',{newest:'Сначала новые',oldest:'Сначала старые'},state.gallerySort,'aria-label="Порядок артефактов"')}<div class="view-switch" role="group" aria-label="Вид галереи">${[['masonry','Мозаика','masonry'],['tiles','Плитка','tiles']].map(([view,label,symbol])=>`<button class="icon-button" data-action="gallery-view" data-view="${view}" aria-label="${label}" title="${label}" aria-pressed="${state.galleryView===view}">${icon(symbol)}</button>`).join('')}</div></div><div id="gallery-results"></div><div class="gallery-footer"><p id="gallery-count" class="list-count"></p>${btn('Папка данных','openData','ghost','folder')}</div>`;
}
function filteredGallery() {
  const words=state.galleryQuery.toLowerCase().trim().split(/\s+/).filter(Boolean);
  return state.gallery.filter(record=>(state.galleryPurpose==='all'||record.purpose===state.galleryPurpose)
    && words.every(word=>[record.id,record.purpose,PURPOSE[record.purpose],record.title,record.path,record.mime_type].join(' ').toLowerCase().includes(word)))
    .sort((a,b)=>((Date.parse(a.created_at)||0)-(Date.parse(b.created_at)||0))*(state.gallerySort==='oldest'?1:-1));
}
function renderGalleryResults() {
  if(!$('#gallery-results'))return;
  const positions=window.AgentBoxMotion?.positions($('#gallery-results'));
  const records=filteredGallery();
  $('#gallery-count').textContent=`${records.length} из ${state.gallery.length}`;
  $('#gallery-results').innerHTML=records.length?`<div class="gallery-grid gallery-${state.galleryView}">${records.map(record=>`<button class="artifact-card" data-action="artifact" data-id="${escape(record.id)}" aria-label="Открыть: ${escape(artifactTitle(record))}"><span class="artifact-thumb">${record.thumbnail?`<img src="${escape(record.thumbnail)}" alt="${escape(artifactTitle(record))}" ${Number(record.width)>0&&Number(record.height)>0?`width="${Number(record.width)}" height="${Number(record.height)}"`:''} loading="lazy">`:icon(record.mime_type==='text/html'?'code':'image')}<span class="artifact-purpose">${escape(PURPOSE[record.purpose]||record.purpose||'Артефакт')}</span><span class="artifact-open">${icon('upRight')}</span></span><span class="artifact-info"><strong>${escape(artifactTitle(record))}</strong><small>${escape(record.width&&record.height?`${record.width} × ${record.height} · `:'')}${timeAgo(record.created_at)}</small></span></button>`).join('')}</div>`:state.gallery.length?empty('Ничего не найдено','Попробуйте другой запрос или тип артефакта.','search'):empty('Пока чистый холст','Рендеры, референсы и снимки появятся здесь после работы с агентом.','image');
  document.querySelectorAll('[data-action="gallery-view"]').forEach(button=>button.setAttribute('aria-pressed',String(button.dataset.view===state.galleryView)));
  window.AgentBoxMotion?.reflow($('#gallery-results'),positions);
}
function logs() { return `<div class="toolbar">${select('log-filter',{all:'Все сообщения',error:'Ошибки и предупреждения',tools:'Вызовы инструментов'},state.logFilter,'aria-label="Тип сообщений"')}<div class="search-field">${icon('search')}<input class="input" id="log-search" value="${escape(state.logQuery)}" placeholder="Поиск в журнале…" aria-label="Поиск в журнале"></div>${btn('Экспорт','exportLogs','ghost','download')}</div><pre id="log-output" class="log-output"></pre><p class="list-count">Последние 200 КБ</p>`; }
function renderLogs() {
  if (!$('#log-output'))return;
  const output=$('#log-output');const atBottom=output.scrollTop+output.clientHeight>=output.scrollHeight-20;const position=output.scrollTop;
  const lines=state.logText.split('\n').filter(line=>line.toLowerCase().includes(state.logQuery.toLowerCase()) && (state.logFilter==='all'||state.logFilter==='error'&&/ERROR|WARNING|Traceback/.test(line)||state.logFilter==='tools'&&line.includes('tool=')));
  output.innerHTML=lines.some(line=>line.trim())?lines.map(line=>`<span class="log-line ${/ERROR|Traceback/.test(line)?'error':line.includes('WARNING')?'warning':''}">${escape(line)}</span>`).join(''):'Сообщения появятся после запуска сервера.';
  output.scrollTop=atBottom?output.scrollHeight:position;
}
function help() { return `<div class="help-hero"><p class="eyebrow">создавайте с контекстом</p><h2>Хороший результат начинается с правильного первого шага</h2><p>AgentBox соединяет агента с вашим компьютером: проверьте окружение, сохраните задачу с критериями и проверяйте результат по реальным файлам.</p></div><div class="page-grid"><div class="stack"><div class="panel"><h3>Рабочий цикл агента</h3><ol class="instructions-list"><li>start_task: задание, критерии и план; для мастер-промпта — режим thorough.</li><li>Прочитать контекст проекта или сцены.</li><li>Выполнить изменения с контрольной точкой или проверкой SHA.</li><li>Посмотреть реальный результат и сохранить record_task_check.</li><li>Получить get_task_review, проверить возможные дефекты и сохранить record_task_review.</li><li>Исправить найденное. Завершить после актуального ревью или сохранить оставшиеся проблемы.</li></ol><div class="notice">Профиль ограничивает набор MCP-инструментов. Python в Blender и терминал выполняются с правами вашего пользователя Windows.</div></div>${masterPromptPanel()}</div><div class="panel"><div class="panel-head"><h3>Инструкции для агента</h3>${btn('Копировать','copy-instructions','ghost','copy')}</div><p class="section-description">Добавьте их в настройки внешнего агента.</p><pre class="instructions-code">${escape(state.info.instructions)}</pre></div></div>`; }
function renderPage() {
  if(!state.config)return;
  const builders={overview,connections,settings,tools,tasks,gallery,logs,help};$('#content').innerHTML=builders[state.page]();
  const tray=$('#save-tray');if(tray?.replaceChildren){const bar=$('#content .save-bar');tray.replaceChildren(...(bar?[bar]:[]));tray.hidden=!bar||!dirty();}
  if(state.page==='overview')overviewLayout=usageLayout();
  syncTunnelFields();
  if(state.page==='tools')renderToolResults();if(state.page==='tasks')renderRecords();if(state.page==='logs')renderLogs();if(state.page==='gallery')renderGalleryResults();
  window.AgentBoxMotion?.mount($('#content'));
}
function syncTunnelFields() {
  const visible=['ngrok','auto'].includes(state.draft.tunnel);
  document.querySelectorAll('[data-field="ngrok_token"],[data-field="ngrok_domain"]').forEach(field=>{
    field.closest('label').hidden=!visible;
  });
}
function animatePage() {
  const content=$('#content');
  clearTimeout(pageAnimationTimer);
  content.classList.remove('page-enter');
  void content.offsetWidth;
  content.classList.add('page-enter');
  window.AgentBoxMotion?.mount(content,{entrance:true});
  pageAnimationTimer=setTimeout(()=>content.classList.remove('page-enter'),650);
}
async function refreshPage() {
  const page=state.page, kind=state.kind, request=++pageRequest;
  pendingPageRead={page,kind,request};
  const current=()=>state.page===page && state.kind===kind && request===pageRequest;
  try {
  if(page==='tasks') {const records=await api.records(kind);if(!current())return;const signature=JSON.stringify(records);if(signature!==renderSignature){state.records=records;renderSignature=signature;renderRecords();}}
  if(page==='gallery') {
    const gallery=await api.gallery();if(!current())return;
    nextOverviewGalleryRefresh=Date.now()+15000;
    const signature=JSON.stringify(gallery.map(r=>[r.id,r.updated_at]));
    if(signature!==gallerySignature){state.gallery=gallery;gallerySignature=signature;if(page==='gallery')renderGalleryResults();else if($('#recent-artifacts'))$('#recent-artifacts').innerHTML=recentArtifacts();}
  }
  if(page==='logs') {const text=await api.logs();if(!current())return;if(text!==state.logText||!$('#log-output').textContent){state.logText=text;renderLogs();}}
  } finally {if(pendingPageRead?.request===request)pendingPageRead=null;}
}
async function refresh() {
  if(polling||!state.config)return;polling=true;
  try {
    state.live=await api.state();
    const live=state.live;const tone=live.error&&!live.running?'error':live.stopping||live.running&&!isOnline()||live.runtime.tunnel_error?'warning':isOnline()?'online':'';
    showDownload(live.installerMessage, live.installing);
    const title=live.stopping?'Остановка':isOnline()?(live.runtime.tunnel_error?'Локально':'Подключён'):live.running?'Запуск':live.error?'Ошибка':'Выключен';
    $('#header-status').className='status-pill '+tone;$('#header-status').innerHTML=`<span class="signal-dot ${tone}"></span>${title}`;
    $('#side-dot').className='signal-dot '+tone;$('#side-status').textContent=live.stopping?'Останавливается':isOnline()?'Сервер работает':live.running?'Запускается':live.error?'Ошибка запуска':'Сервер выключен';
    const power=$('#server-control');power.disabled=live.stopping;power.dataset.action=live.running?'stop':'start';
    power.classList.toggle('server-running',Boolean(live.running));
    power.innerHTML=icon(live.running?'stop':'play')+`<span>${live.stopping?'Остановка…':live.running?'Остановить сервер':'Запустить сервер'}</span>`;
    $('#error-banner').hidden=!live.error||live.running;$('#error-banner').textContent=live.error;
    if(state.page==='overview'||state.page==='connections') {const signature=JSON.stringify([live.running,live.stopping,live.runtime,live.activity,live.usage,live.toolCount,state.showToken]);if(signature!==renderSignature){renderSignature=signature;if(state.page==='overview')updateOverview();else renderPage();}}
    if(state.page==='settings'&&$('#browser-state')) {$('#browser-state').textContent=live.installing?live.installerMessage:(live.installerMessage|| (live.browserInstalled?'Chromium установлен.':'Chromium ещё не установлен.'));const install=document.querySelector('[data-action="installBrowser"]');install.disabled=live.installing;install.innerHTML=icon('download')+(live.installing?'Устанавливается…':live.browserInstalled?'Переустановить':'Установить Chromium');}
    if(pendingPageRead?.page!==state.page||pendingPageRead?.kind!==state.kind)await refreshPage();
  } catch(error) { $('#error-banner').hidden=false;$('#error-banner').textContent=error.message; }
  finally {polling=false;}
}
function showWizard() {
  $('#modal').innerHTML=`<div class="wizard-body"><div class="wizard-brand"><img src="logo.svg" alt="">AgentBox</div><h2>Начнём с вашего пространства</h2><p>Выберите папку проекта и доступные инструменты.</p><span class="field-label">Рабочая папка</span><div class="input-row"><input class="input" data-field="workspace" value="${escape(state.draft.workspace)}" aria-label="Рабочая папка">${btn('Выбрать','chooseWorkspace','ghost','folder')}</div><div class="field-grid"><label class="span-2"><span class="field-label">Подключение</span>${select('tunnel',{none:'Локально · без туннеля',tailscale:'Tailscale Funnel · постоянная ссылка',cloudflare:'Cloudflare · временная ссылка',ngrok:'ngrok · свой токен и домен',auto:'Автоматически'},state.draft.tunnel)}</label>${input('ngrok_token','Токен ngrok','password')}${input('ngrok_domain','Домен ngrok')}</div><span class="field-label">Профиль доступа</span>${profileCards(true)}<p class="wizard-error" id="wizard-error"></p><div class="modal-actions">${btn('Настроить и начать','setup-save','primary','arrow')}</div></div>`;
  syncTunnelFields();
  if(!$('#modal').open)$('#modal').showModal();
}
async function artifact(id,items=null) {
  const request=++preview.request;
  preview.id=id;preview.record=null;preview.zoom=1;preview.x=0;preview.y=0;preview.drag=null;
  preview.items=items||((state.page==='gallery'?filteredGallery():state.gallery).slice());
  if(!preview.items.some(record=>record.id===id))preview.items=[{id}];
  $('#modal').classList.add('artifact-dialog');$('#modal').setAttribute('aria-label','Просмотр артефакта');renderPreview();
  if(!$('#modal').open)$('#modal').showModal();
  try {
    const record=await api.artifact(id);
    if(request!==preview.request||!$('#modal').open)return;
    preview.record=record;renderPreview();$('#preview-stage')?.focus({preventScroll:true});
  } catch(error) {
    if(request!==preview.request||!$('#modal').open)return;
    renderPreview(error.message);throw error;
  }
}
function renderPreview(error='') {
  const record=preview.record||preview.items.find(item=>item.id===preview.id)||{id:preview.id};
  const index=preview.items.findIndex(item=>item.id===preview.id),canZoom=Boolean(preview.record?.preview);
  $('#modal').innerHTML=`<div class="modal-preview"><div class="modal-top"><div><h2>${escape(artifactTitle(record))}</h2><p class="preview-meta">${escape(PURPOSE[record.purpose]||'')}${record.width&&record.height?` · ${escape(record.width)} × ${escape(record.height)}`:''}<span>${index+1} / ${preview.items.length}</span></p></div><button class="icon-button" data-action="modal-close" aria-label="Закрыть просмотр" title="Закрыть · Esc">${icon('x')}</button></div><div id="preview-stage" class="preview-stage" tabindex="0" aria-label="Изображение. Колесо мыши меняет масштаб, стрелки листают изображения." aria-busy="${!preview.record&&!error}">${error?`<div class="preview-empty">${icon('image')}<p>${escape(error)}</p></div>`:preview.record?(canZoom?`<img id="preview-image" src="${escape(record.preview)}" alt="${escape(artifactTitle(record))}" draggable="false">`:`<div class="preview-empty">${icon('code')}<p>Откройте файл во внешнем приложении</p></div>`):`<div class="preview-empty"><span class="loader"></span><p>Загружаем изображение…</p></div>`}<button class="icon-button preview-arrow previous" data-action="preview-step" data-step="-1" aria-label="Предыдущее изображение" title="Предыдущее · ←" ${index<=0?'disabled':''}>${icon('chevron')}</button><button class="icon-button preview-arrow next" data-action="preview-step" data-step="1" aria-label="Следующее изображение" title="Следующее · →" ${index>=preview.items.length-1?'disabled':''}>${icon('chevron')}</button></div><div class="preview-controls"><div class="zoom-controls" role="group" aria-label="Масштаб изображения"><button class="icon-button" data-action="preview-zoom" data-delta="-.5" aria-label="Уменьшить" disabled>${icon('minus')}</button><span id="preview-zoom" aria-label="Масштаб">100%</span><button class="icon-button" data-action="preview-zoom" data-delta=".5" aria-label="Увеличить" ${canZoom?'':'disabled'}>${icon('plus')}</button><button class="icon-button" data-action="preview-fit" aria-label="Вписать изображение" title="Вписать · 0" ${canZoom?'':'disabled'}>${icon('fit')}</button></div><div class="preview-actions">${btn('','copy-artifact-id','ghost','copy',`data-id="${escape(preview.id)}" aria-label="Копировать ID" title="Копировать ID"`)}${btn('Открыть файл','openArtifact','primary','upRight',`data-id="${escape(preview.id)}" ${preview.record?'':'disabled'}`)}</div></div>${preview.items.length>1?`<div class="preview-filmstrip" role="group" aria-label="Изображения">${preview.items.map(item=>`<button class="preview-thumbnail ${item.id===preview.id?'selected':''}" data-action="preview-select" data-id="${escape(item.id)}" aria-label="${escape(artifactTitle(item))}" aria-pressed="${item.id===preview.id}" title="${escape(artifactTitle(item))}">${item.thumbnail?`<img src="${escape(item.thumbnail)}" alt="" loading="lazy">`:icon('image')}</button>`).join('')}</div>`:''}</div>`;
  $('.preview-thumbnail.selected')?.scrollIntoView({block:'nearest',inline:'center'});
}
function setPreviewZoom(value) {
  if(!preview.record?.preview)return;
  preview.zoom=Math.min(4,Math.max(1,value));
  const image=$('#preview-image'),stage=$('#preview-stage');if(!image||!stage)return;
  const limitX=Math.max(0,(image.clientWidth*preview.zoom-stage.clientWidth)/2),limitY=Math.max(0,(image.clientHeight*preview.zoom-stage.clientHeight)/2);
  preview.x=Math.min(limitX,Math.max(-limitX,preview.x));preview.y=Math.min(limitY,Math.max(-limitY,preview.y));
  image.style.transform=`translate(${preview.x}px, ${preview.y}px) scale(${preview.zoom})`;
  stage.classList.toggle('is-zoomed',preview.zoom>1);
  $('#preview-zoom').textContent=`${Math.round(preview.zoom*100)}%`;
  document.querySelectorAll('[data-action="preview-zoom"]').forEach(button=>button.disabled=Number(button.dataset.delta)<0?preview.zoom<=1:preview.zoom>=4);
}
async function stepPreview(step) {
  const index=preview.items.findIndex(record=>record.id===preview.id),record=preview.items[index+step];
  if(record)await artifact(record.id,preview.items);
}
function buildPalette() {
  const words=$('#palette-search').value.toLowerCase().split(/\s+/).filter(Boolean);
  const entries=PAGES.map(([page,title,symbol,heading,description])=>({title,symbol,keywords:heading+' '+description,category:'Раздел',run:()=>navigate(page)}));
  agents(state.config).forEach((agent,index)=>entries.push({title:`Открыть папку: ${agentLabel(agent,index+1)}`,symbol:'folder',keywords:'рабочая папка проект файлы агент',category:'Действие',run:()=>api.openWorkspace(agent.id)}));
  entries.push({title:'Копировать ссылку MCP',symbol:'link',keywords:'подключение адрес',category:'Действие',run:()=>api.copy(baseURL()+'/mcp')});
  entries.push({title:state.live?.running?'Остановить сервер':'Запустить сервер',symbol:state.live?.running?'stop':'play',keywords:'MCP запуск остановка',category:'Действие',run:()=>$('#server-control').click()});
  entries.push({title:document.documentElement.dataset.theme==='light'?'Тёмная тема':'Светлая тема',symbol:document.documentElement.dataset.theme==='light'?'moon':'sun',keywords:'тема оформление цвет',category:'Действие',run:()=>$('#theme-toggle').click()});
  if(words.length)state.tools.forEach(tool=>entries.push({title:tool.name,symbol:'tools',keywords:(RU_TOOLS[tool.name]||tool.description)+' '+GROUPS[tool.group],category:'Инструмент',run:async()=>{await navigate('tools');if(state.page==='tools'){state.toolQuery=tool.name;state.toolGroup='all';renderPage();}}}));
  paletteActions=entries.filter(entry=>words.every(word=>(entry.title+' '+entry.keywords).toLowerCase().includes(word))).slice(0,14);paletteIndex=0;renderPalette();
}
function renderPalette() { $('#palette-results').innerHTML=paletteActions.length?paletteActions.map((entry,index)=>`<button class="palette-item ${index===paletteIndex?'selected':''}" data-action="palette-select" data-index="${index}">${icon(entry.symbol)}${escape(entry.title)}<small>${entry.category}</small></button>`).join(''):'<div class="section-description">Ничего не найдено.</div>'; }
function openPalette() { if(!state.config||$('#modal').open)return;$('#palette-search').value='';buildPalette();$('#palette').showModal();$('#palette-search').focus(); }
async function activatePalette(index) { const entry=paletteActions[index];if(!entry)return;$('#palette').close();await entry.run(); }

document.addEventListener('click', async event => {
  const element=event.target.closest('[data-action],[data-page]');if(!element||element.disabled)return;
  if(element.dataset.page){await perform(()=>navigate(element.dataset.page),element);return;}
  await perform(async()=>{
    const action=element.dataset.action;
    if(['minimize','maximize','close','openData','installBrowser'].includes(action)){await api[action]();return;}
    if(action==='start'){if(!state.config.setup_complete){showWizard();return;}await api.start();renderSignature='';await refresh();}
    else if(action==='navigate-connections')await navigate('connections');
    else if(action==='capability'){await navigate('tools');if(state.page==='tools'){state.toolGroup=element.dataset.group;state.toolQuery='';renderPage();}}
    else if(action==='theme')await switchTheme(element);
    else if(action==='sidebar')setSidebar(document.documentElement.dataset.sidebar!=='compact');
    else if(action==='gallery-view'){if(!['masonry','tiles'].includes(element.dataset.view)||state.galleryView===element.dataset.view)return;state.galleryView=element.dataset.view;try{localStorage.setItem('agentbox-gallery-view',state.galleryView);}catch{}renderGalleryResults();const results=$('#gallery-results');clearTimeout(galleryAnimationTimer);results.classList.remove('gallery-view-enter');void results.offsetWidth;results.classList.add('gallery-view-enter');galleryAnimationTimer=setTimeout(()=>results.classList.remove('gallery-view-enter'),400);}
    else if(action==='stop'){const stop=api.stop();setTimeout(refresh,150);await stop;await refresh();}
    else if(action==='refresh'){renderSignature='';nextOverviewGalleryRefresh=0;await refresh();toast('Обновлено');}
    else if(action==='palette')openPalette();
    else if(action==='palette-select')await activatePalette(Number(element.dataset.index));
    else if(action==='chooseWorkspace'){const id=element.dataset.agentId||'default';const folder=await api.chooseWorkspace({id,path:findAgent(id).workspace});if(folder)applyAgentFolder(id,folder);}
    else if(action==='share-folder'){applyAgentFolder(element.dataset.agentId,findAgent(element.dataset.sourceId).workspace);toast('Папка выбрана. Сохраните, чтобы применить.');}
    else if(action==='openWorkspace')await api.openWorkspace(element.dataset.agentId||'default');
    else if(action==='agent-tab')selectAgentTab(element.dataset.agentId);
    else if(action==='save')await save();
    else if(action==='discard')discard();
    else if(action==='modal-save')resolveModal('save');
    else if(action==='modal-discard')resolveModal('discard');
    else if(action==='modal-confirm')resolveModal('confirm');
    else if(action==='modal-cancel'||action==='modal-close')resolveModal('cancel');
    else if(action==='setup-save'){try{state.draft.setup_complete=true;await save();$('#modal').close();renderPage();}catch(error){state.draft.setup_complete=false;$('#wizard-error').textContent=error.message;}}
    else if(action==='install-blender-fix'){element.textContent='Устанавливается…';const result=await api.installBlenderFix();toast(result.message);renderPage();}
    else if(action==='add-profile'){if(dirty())await save();state.config=await api.addProfile();state.draft=structuredClone(state.config);state.settingsAgent=state.config.agent_profiles.at(-1).id;markDirty();renderPage();toast(`Агент ${agents().length} создан. Настройте папку и доступ, затем перезапустите сервер.`);}
    else if(action==='rotate-agent-token'){
      const id=element.dataset.agentId,number=agentNumber(id);
      if(await confirmAction(`Обновить токен агента ${number}?`,'Старый токен перестанет работать после перезапуска сервера. Клиент этого агента нужно будет подключить заново.','Обновить токен')!=='confirm')return;
      if(dirty())await save();
      state.config=id==='default'?await api.rotateToken():await api.rotateProfileToken(id);state.draft=structuredClone(state.config);markDirty();renderPage();
      toast(`Токен агента ${number} обновлён. Перезапустите сервер и переподключите этого агента.`);
    }
    else if(action==='probeBlender'){const agent=findAgent(element.dataset.agentId);const result=await api.probeBlender({id:agent.id,host:agent.blender_host,port:agent.blender_port});toast(result.message);}
    else if(action==='copy-url'||action==='copy-endpoint'){await api.copy(baseURL()+'/'+(element.dataset.endpoint||'mcp'));toast('Ссылка скопирована');}
    else if(action==='copy-token'){await api.copy(connectionConfig().bearer_token);toast('Токен скопирован');}
    else if(action==='copy-auth-header'){await api.copy('Authorization');toast('Заголовок Authorization скопирован');}
    else if(action==='copy-auth-value'){await api.copy('Bearer '+connectionConfig().bearer_token);toast('Значение Bearer скопировано');}
    else if(action==='show-token'){state.showToken=!state.showToken;renderPage();}
    else if(action==='copy-json'){await api.copy(JSON.stringify({mcpServers:{agentbox:{url:baseURL()+'/mcp',headers:{Authorization:'Bearer '+connectionConfig().bearer_token}}}},null,2));toast('JSON скопирован; содержит токен');}
    else if(action==='copy-instructions'){await api.copy(state.info.instructions);toast('Инструкции скопированы');}
    else if(action==='copy-master-prompt'){await api.copy(state.info.master_prompt);toast('Мастер-промпт скопирован');}
    else if(action==='record-kind'){state.kind=element.dataset.kind;state.selected=null;renderSignature='';state.records=[];renderPage();await refreshPage();}
    else if(action==='record-select'){state.selected=element.dataset.id;renderRecords();}
    else if(action==='record-json'){state.rawRecord=!state.rawRecord;renderRecords();}
    else if(action==='copy-record'){await api.copy(state.selected);toast('ID скопирован');}
    else if(action==='cancelJob'){await api.cancelJob(state.selected);toast('Запрос отмены отправлен');await refreshPage();}
    else if(action==='activity'){state.kind=element.dataset.kind;state.recordQuery='';state.recordFilter='all';await navigate('tasks');state.selected=element.dataset.id;renderRecords();}
    else if(action==='artifact')await artifact(element.dataset.id);
    else if(action==='preview-step')await stepPreview(Number(element.dataset.step));
    else if(action==='preview-select')await artifact(element.dataset.id,preview.items);
    else if(action==='preview-zoom')setPreviewZoom(preview.zoom+Number(element.dataset.delta));
    else if(action==='preview-fit'){preview.x=0;preview.y=0;setPreviewZoom(1);}
    else if(action==='openArtifact')await api.openArtifact(element.dataset.id);
    else if(action==='copy-artifact-id'){await api.copy(element.dataset.id);toast('ID скопирован');}
    else if(action==='exportLogs'){if(await api.exportLogs())toast('Журнал сохранён');}
  },element);
});
function applyAgentFolder(id, folder) {
  setAgentField(id,'workspace',folder);
  document.querySelectorAll(`[data-agent-field="workspace"][data-agent-id="${CSS.escape(id)}"]${id==='default'?',[data-field="workspace"]':''}`).forEach(input=>input.value=folder);
  markDirty();refreshAgentSummary();
}
function selectAgentTab(id, focus=false) {
  state.settingsAgent=findAgent(id).id;
  const editor=$('#agent-editor');if(!editor){renderPage();return;}
  editor.outerHTML=agentEditor();refreshAgentSummary();
  if(focus)document.getElementById('agent-tab-'+state.settingsAgent)?.focus();
}
function confirmAction(title, text, label) {
  $('#modal').innerHTML=`<div class="modal-body"><h2>${escape(title)}</h2><p>${escape(text)}</p><div class="modal-actions">${btn('Отмена','modal-cancel','ghost')}${btn(escape(label),'modal-confirm','primary')}</div></div>`;
  $('#modal').showModal(); return new Promise(resolve => { modalResolve=resolve; });
}
function fieldChanged(element) {
  if(element.dataset.agentField){updateAgentField(element);return;}
  const field=element.dataset.field;if(!field)return;
  if(field==='connection-profile'){state.connectionProfile=element.value;state.showToken=false;renderPage();return;}
  if(field==='tools-agent'){state.toolsAgent=element.value;renderPage();return;}
  if(field==='tool-group'){state.toolGroup=element.value;renderToolResults();return;}
  if(field==='record-status'){state.recordFilter=element.value;renderRecords();return;}
  if(field==='log-filter'){state.logFilter=element.value;renderLogs();return;}
  if(field==='gallery-purpose'){state.galleryPurpose=element.value;renderGalleryResults();return;}
  if(field==='gallery-sort'){state.gallerySort=element.value==='oldest'?'oldest':'newest';renderGalleryResults();return;}
  if(field==='group'){const set=new Set(state.draft.enabled_groups);element.checked?set.add(element.dataset.group):set.delete(element.dataset.group);state.draft.enabled_groups=[...set];renderToolResults();}
  else if(field==='tool'){const set=new Set(state.draft.disabled_tools);element.checked?set.delete(element.dataset.tool):set.add(element.dataset.tool);state.draft.disabled_tools=[...set];}
  else {state.draft[field]=element.type==='checkbox'?element.checked:element.type==='number'?(element.value===''?null:Number(element.value)):element.value;}
  markDirty();
  if(field==='tunnel')syncTunnelFields();
  if(field==='access_mode'){if($('#modal').open&&$('#wizard-error'))document.querySelectorAll('#modal .profile-option').forEach(option=>option.classList.toggle('selected',option.querySelector('input').checked));else if(state.page==='tools')renderPage();}
}
document.addEventListener('input',event=>{
  const element=event.target;
  if(element.dataset.agentField){if(element.matches('input:not([type="checkbox"]):not([type="radio"])'))updateAgentField(element);return;}
  if(element.id==='tool-search'){state.toolQuery=element.value;renderToolResults();}
  else if(element.id==='record-search'){state.recordQuery=element.value;renderRecords();}
  else if(element.id==='log-search'){state.logQuery=element.value;renderLogs();}
  else if(element.id==='gallery-search'){state.galleryQuery=element.value;renderGalleryResults();}
  else if(element.id==='palette-search')buildPalette();
  else if(element.matches('input[data-field]:not([type="checkbox"]):not([type="radio"])'))fieldChanged(element);
});
document.addEventListener('change',event=>{if(event.target.matches('select[data-field],input[type="checkbox"][data-field],input[type="radio"][data-field],[data-agent-field]'))fieldChanged(event.target);});
document.addEventListener('keydown',event=>{
  if(preview.id&&$('#modal').open&&!event.target.matches?.('input,textarea,select,[contenteditable="true"]')) {
    if(event.key==='ArrowLeft'||event.key==='ArrowRight'){event.preventDefault();void perform(()=>stepPreview(event.key==='ArrowRight'?1:-1));return;}
    if(['+','=','-','0'].includes(event.key)){event.preventDefault();if(event.key==='0'){preview.x=0;preview.y=0;setPreviewZoom(1);}else setPreviewZoom(preview.zoom+(event.key==='-'?-.5:.5));return;}
  }
  const tab=event.target.closest?.('.agent-tab');
  if(tab&&['ArrowLeft','ArrowRight','Home','End'].includes(event.key)){
    event.preventDefault();const list=agents(),index=list.findIndex(agent=>agent.id===tab.dataset.agentId);
    const next=event.key==='Home'?0:event.key==='End'?list.length-1:(index+(event.key==='ArrowRight'?1:-1)+list.length)%list.length;
    selectAgentTab(list[next].id,true);return;
  }
  if((event.ctrlKey||event.metaKey)&&event.key.toLowerCase()==='k'){event.preventDefault();openPalette();}
  if($('#palette').open){if(event.key==='ArrowDown'||event.key==='ArrowUp'){event.preventDefault();paletteIndex=Math.max(0,Math.min(paletteActions.length-1,paletteIndex+(event.key==='ArrowDown'?1:-1)));renderPalette();$('.palette-item.selected')?.scrollIntoView({block:'nearest'});}if(event.key==='Enter'){event.preventDefault();void perform(()=>activatePalette(paletteIndex));}}
});
document.addEventListener('pointerdown',event=>{
  const stage=event.target.closest('#preview-stage');
  if(stage&&preview.zoom>1&&event.button===0&&!event.target.closest('button')){preview.drag={pointer:event.pointerId,startX:event.clientX,startY:event.clientY,x:preview.x,y:preview.y};stage.setPointerCapture(event.pointerId);stage.classList.add('is-dragging');event.preventDefault();return;}
  const button=event.target.closest('.btn,.nav-item');
  if(!button || button.disabled)return;
  const rect=button.getBoundingClientRect(), ripple=document.createElement('span');
  ripple.className='ripple'; ripple.setAttribute('aria-hidden','true');
  ripple.style.left=`${event.clientX-rect.left}px`;ripple.style.top=`${event.clientY-rect.top}px`;
  button.append(ripple);ripple.addEventListener('animationend',()=>ripple.remove(),{once:true});
  setTimeout(()=>ripple.remove(),700);
});
document.addEventListener('pointermove',event=>{if(preview.drag?.pointer!==event.pointerId)return;preview.x=preview.drag.x+event.clientX-preview.drag.startX;preview.y=preview.drag.y+event.clientY-preview.drag.startY;setPreviewZoom(preview.zoom);});
function endPreviewDrag(event){if(preview.drag?.pointer!==event.pointerId)return;const stage=$('#preview-stage');if(stage?.hasPointerCapture(event.pointerId))stage.releasePointerCapture(event.pointerId);stage?.classList.remove('is-dragging');preview.drag=null;}
document.addEventListener('pointerup',endPreviewDrag);document.addEventListener('pointercancel',endPreviewDrag);
document.addEventListener('wheel',event=>{if(!event.target.closest?.('#preview-stage')||!preview.record?.preview||!event.deltaY)return;event.preventDefault();setPreviewZoom(preview.zoom+(event.deltaY<0?.25:-.25));},{passive:false});
document.addEventListener('dblclick',event=>{if(!event.target.closest?.('#preview-stage')||event.target.closest('button'))return;preview.x=0;preview.y=0;setPreviewZoom(preview.zoom>1?1:2);});
$('#modal').addEventListener('cancel',event=>{if($('#wizard-error')){event.preventDefault();return;}if(modalResolve||preview.id){event.preventDefault();resolveModal('cancel');}});
function showDownload(message, installing) {
  const banner=$('#download-banner');banner.hidden=!message&&!installing;
  $('#download-title').textContent=installing?'Загрузка и установка Chromium':message?.startsWith('Ошибка')?'Установка не завершена':'Установка браузера';
  $('#download-message').textContent=message||'Подготовка загрузки…';
  const progress=$('#download-progress');progress.hidden=!installing;
  const percentages=[...(message||'').matchAll(/(\d{1,3})%/g)];
  if(percentages.length){progress.max=100;progress.value=Math.min(100,Number(percentages.at(-1)[1]));}else progress.removeAttribute('value');
}
api.onProgress(message=>{showDownload(message,!message.startsWith('Ошибка')&&message!=='Chromium установлен');if($('#browser-state'))$('#browser-state').textContent=message;});
api.onDiscard(()=>discard());

const splashStart=Date.now();
function revealApp(immediate=false) {
  const splash=$('#splash'), pageAtStart=state.page;
  const wait=immediate?0:Math.max(0,1700-(Date.now()-splashStart));
  setTimeout(()=>{
    if(splash){splash.classList.add('leaving');setTimeout(()=>splash.remove(),750);}
    if(state.page===pageAtStart)animatePage();
  },wait);
}

async function init() {
  hydrateIcons();$('#navigation').innerHTML=PAGES.map(([page,title,symbol],index)=>`${index===0?'<span class="nav-label">Рабочее пространство</span>':index===6?'<div class="nav-separator"></div><span class="nav-label">Приложение</span>':''}<button class="nav-item ${page==='overview'?'active':''}" data-page="${page}" aria-label="${title}" title="${title}" aria-current="${page==='overview'?'page':'false'}">${icon(symbol)}<span>${title}</span><span class="nav-arrow" aria-hidden="true"></span></button>`).join('');
  let theme='dark';try{theme=localStorage.getItem('agentbox-theme')||theme;}catch{}setTheme(theme,false);
  let compact=false;try{compact=localStorage.getItem('agentbox-sidebar')==='compact';const view=localStorage.getItem('agentbox-gallery-view');if(['masonry','tiles'].includes(view))state.galleryView=view;}catch{}setSidebar(compact,false);
  updateNavigation();if(typeof ResizeObserver!=='undefined')new ResizeObserver(updateNavigation).observe($('#navigation'));
  $('main').addEventListener('scroll',()=>$('.page-header').classList.toggle('is-scrolled',$('main').scrollTop>12),{passive:true});
  window.addEventListener('resize',()=>{if(preview.id)setPreviewZoom(preview.zoom);});
  try {
    state.info=await api.bootstrap();state.config=state.info.config;state.draft=structuredClone(state.config);state.tools=state.info.tools;
    await refresh();renderPage();revealApp();if(!state.config.setup_complete)showWizard();
    setInterval(refresh,1800);
    state.ready=true;
  } catch(error) {$('#content').innerHTML=empty('Локальная служба недоступна',escape(error.message),'terminal');revealApp(true);}
}
void init();
