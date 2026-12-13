const { app, BrowserWindow, ipcMain, dialog, shell, clipboard, Menu, screen } = require('electron');
const { spawn } = require('node:child_process');
const fs = require('node:fs/promises');
const path = require('node:path');
const crypto = require('node:crypto');
const { PythonBridge } = require('./bridge.cjs');

let window, bridge, server, installer, runningConfig, savedConfig, unsavedDraft;
let quitting = false, closing = false, stopping = null, serverError = '', installerMessage = '';
const controlToken = (process.argv.includes('--smoke-test') ? '-' : '') + crypto.randomBytes(32).toString('base64url');
const sourceRoot = path.resolve(__dirname, '..');
let dataDirectory, backend;
const launchTime = Date.now();
const baseDirectory = app.isPackaged ? (process.env.PORTABLE_EXECUTABLE_DIR || path.dirname(app.getPath('exe'))) : path.dirname(sourceRoot);
// From sources: the owner's layout keeps data in AgentBox_App next to them; a plain checkout uses <repo>/data.
const sourceData = require('node:fs').existsSync(path.join(baseDirectory, 'AgentBox_App')) ? 'AgentBox_App/data' : 'data';
dataDirectory = path.resolve(process.env.AGENTBOX_DATA_DIR || path.join(baseDirectory, app.isPackaged ? 'data' : sourceData));
// Keep Chromium caches and the instance lock separate for each portable copy.
app.setPath('userData', path.join(dataDirectory, 'electron-profile'));
function startupLog(message) {
  void fs.mkdir(path.join(dataDirectory, 'logs'), { recursive: true }).then(() =>
    fs.appendFile(path.join(dataDirectory, 'logs/startup.log'), `${new Date().toISOString()} +${Date.now()-launchTime}ms ${redact(message)}\n`)).catch(() => {});
}
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));

function command(args) {
  return app.isPackaged ? [path.join(process.resourcesPath, 'backend', 'AgentBoxServer.exe'), args]
    // From sources: the .venv that INSTALL.bat creates next to source/ wins over the system Python.
    : [process.env.AGENTBOX_PYTHON || [path.join(sourceRoot, '..', '.venv', 'Scripts', 'python.exe')].find(require('node:fs').existsSync) || 'python', ['-u', path.join(sourceRoot, 'electron_backend.py'), ...args]];
}
function spawnBackend(args) {
  const [program, arguments_] = command(args);
  return spawn(program, arguments_, { cwd: backend, env: { ...process.env, AGENTBOX_DATA_DIR: dataDirectory,
    PYTHONUTF8: '1', PYTHONIOENCODING: 'utf-8:backslashreplace' }, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'] });
}
function redact(text) {
  for (const token of [controlToken, savedConfig?.bearer_token, savedConfig?.ngrok_token, ...(savedConfig?.agent_profiles||[]).map(p=>p.token)]) if (token) text = text.replaceAll(token, '[REDACTED]');
  return text;
}
async function stopServer() {
  if (stopping) return stopping;
  if (!server) return;
  const owned = server;
  stopping = (async () => {
    try { await fetch(`http://127.0.0.1:${runningConfig.port}/admin/stop`, {
      method: 'POST', headers: { Authorization: 'Bearer ' + controlToken }, signal: AbortSignal.timeout(2500) }); } catch {}
    const deadline = Date.now() + 13000;
    while (server === owned && Date.now() < deadline) await delay(100);
    if (server === owned && owned.pid) {
      await new Promise(resolve => {
        const kill = spawn('taskkill', ['/PID', String(owned.pid), '/T', '/F'], { windowsHide: true });
        kill.on('error', resolve); kill.on('exit', resolve);
      });
    }
  })().finally(() => { stopping = null; });
  return stopping;
}
// Crash recovery: an unexpected server exit is restarted at most 3 times per 5 minutes.
const restartTimes = [];
function scheduleRestart(code) {
  const now = Date.now();
  while (restartTimes.length && now - restartTimes[0] > 300000) restartTimes.shift();
  if (restartTimes.length >= 3) { startupLog('Server restart limit reached'); return; }
  restartTimes.push(now);
  startupLog('Server exited unexpectedly (code ' + code + '); restarting');
  setTimeout(() => {
    if (!server && !stopping && !closing && !quitting)
      startServer(true).catch(error => { serverError = redact(error.message); startupLog('Server restart failed: ' + error.message); });
  }, 2500);
}
async function startServer(auto = false) {
  if (server || stopping) return;
  if (unsavedDraft && !auto) throw new Error('Сначала сохраните изменения в настройках и доступе.');
  runningConfig = structuredClone(savedConfig); serverError = '';
  const owned = spawnBackend(['--server', '--config', path.join(dataDirectory, 'config.json'), '--control-token=' + controlToken]);
  server = owned;
  owned.stdout.on('data', () => {}); // Drain pipes; full log lives in data/logs.
  owned.stderr.on('data', chunk => { serverError = redact((serverError + chunk.toString('utf8')).slice(-3000)); });
  owned.on('error', error => { serverError = error.message; if (server === owned) server = null; });
  owned.on('exit', code => {
    const unexpected = server === owned && !stopping && !closing && !quitting;
    if (server === owned) server = null;
    if (code && !serverError) serverError = `Сервер завершился с кодом ${code}`;
    if (unexpected) scheduleRestart(code);
  });
}
async function saveConfig(draft) {
  if (stopping) throw new Error('Сервер останавливается. Сохраните настройки после остановки.');
  savedConfig = await bridge.call('save-config', draft);
  unsavedDraft = null;
  if (!server) return savedConfig;
  const owned = server;
  const workspaces = { default: savedConfig.workspace };
  for (const profile of runningConfig.agent_profiles || []) {
    const saved = savedConfig.agent_profiles.find(p => p.id === profile.id);
    if (saved) workspaces[profile.id] = saved.workspace;
  }
  // The window can be saved while Python is still importing; wait for the new server to listen.
  const deadline = Date.now() + 30000;
  while (server === owned) {
    try {
      const response = await fetch(`http://127.0.0.1:${runningConfig.port}/admin/apply-workspaces`, {
        method: 'POST', headers: { Authorization: 'Bearer ' + controlToken, 'Content-Type': 'application/json' },
        body: JSON.stringify({ workspaces }), signal: AbortSignal.timeout(2000) });
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || 'Сервер не применил рабочие папки');
      if (server === owned) {
        runningConfig = { ...runningConfig, workspace: result.workspaces.default,
          agent_profiles: runningConfig.agent_profiles.map(p => ({ ...p, workspace: result.workspaces[p.id] })) };
      }
      return savedConfig;
    } catch (error) {
      // Startup may still be importing Python. Retry connection failures briefly.
      if (error instanceof TypeError && Date.now() < deadline) { await delay(150); continue; }
      if (server !== owned) break;
      throw new Error('Настройки сохранены, но рабочие папки пока не применены: ' + error.message + '. Повторите сохранение или перезапустите сервер.');
    }
  }
  return savedConfig;
}
// Agent 1 is stored at the top level of the config (id "default"); added agents are in agent_profiles.
function agentIndex(id) { return id && id !== 'default' ? 1 + (savedConfig.agent_profiles || []).findIndex(p => p.id === id) : 0; }
function agentFolder(id) {
  const profile = id && id !== 'default' ? (savedConfig.agent_profiles || []).find(p => p.id === id) : null;
  return profile ? profile.workspace : savedConfig.workspace;
}
async function getState() {
  const state = await bridge.call('state');
  if (!server || state.runtime.pid !== server.pid) state.runtime = {};
  return { ...state, running: Boolean(server), stopping: Boolean(stopping), error: serverError,
    config: server ? runningConfig : savedConfig, installing: Boolean(installer), installerMessage };
}
function handle(name, callback) {
  ipcMain.handle('agentbox:' + name, async (event, payload) => {
    if (event.sender !== window?.webContents || event.senderFrame !== window.webContents.mainFrame)
      throw new Error('Недоступный источник запроса');
    try { return await callback(payload); } catch (error) { throw new Error(redact(error.message)); }
  });
}
async function openPath(file) { const error = await shell.openPath(file); if (error) throw new Error(error); }
async function confirmClose() {
  if (closing) return;
  if (unsavedDraft) {
    const { response } = await dialog.showMessageBox(window, { type: 'question', title: 'Несохранённые изменения',
      message: 'Сохранить изменения перед закрытием?', buttons: ['Сохранить', 'Не сохранять', 'Отмена'], defaultId: 0, cancelId: 2 });
    if (response === 2) return;
    if (response === 0) {
      try { savedConfig = await bridge.call('save-config', unsavedDraft); }
      catch (error) { await dialog.showMessageBox(window, { type: 'error', message: error.message }); return; }
    }
  }
  closing = true; unsavedDraft = null;
  await stopServer();
  if (installer?.pid) {
    await new Promise(resolve => {
      const kill = spawn('taskkill', ['/PID', String(installer.pid), '/T', '/F'], { windowsHide: true });
      kill.on('error', resolve); kill.on('exit', resolve);
    });
  }
  bridge?.close(); quitting = true; window.destroy(); app.quit();
}

if (!app.requestSingleInstanceLock()) app.quit();
else {
  app.on('second-instance', () => { if (window) { if (window.isMinimized()) window.restore(); window.show(); window.focus(); } });
  app.whenReady().then(async () => {
    backend = app.isPackaged ? path.join(process.resourcesPath, 'backend') : sourceRoot;
    startupLog('Electron ready');
    await fs.mkdir(dataDirectory, { recursive: true });
    const [program, arguments_] = command([]);
    bridge = new PythonBridge(program, arguments_, { cwd: backend, env: { ...process.env, AGENTBOX_DATA_DIR: dataDirectory, PYTHONUTF8: '1', PYTHONIOENCODING: 'utf-8:backslashreplace' } });
    Menu.setApplicationMenu(null);
    const display = screen.getPrimaryDisplay().workAreaSize;
    window = new BrowserWindow({ width: Math.min(1440, display.width), height: Math.min(960, display.height), minWidth: Math.min(1080, display.width), minHeight: Math.min(740, display.height), frame: false,
      show: false, backgroundColor: '#041012', title: 'AgentBox',
      icon: app.isPackaged ? path.join(process.resourcesPath, 'backend', 'agentbox.ico') : path.join(sourceRoot, 'assets', 'agentbox.ico'),
      webPreferences: { preload: path.join(__dirname, 'preload.cjs'), contextIsolation: true, nodeIntegration: false, sandbox: true,
        backgroundThrottling: false, offscreen: process.argv.includes('--smoke-test') } });
    window.once('show', () => startupLog('Window visible'));
    window.webContents.on('render-process-gone', (event, details) => startupLog('Renderer exited: ' + details.reason));
    // The window never opens pages itself. The only external link, the author's channel in the footer,
    // is handed to the system browser; the address is compared exactly.
    window.webContents.setWindowOpenHandler(({ url }) => {
      if (url === 'https://t.me/nixoryabuse') shell.openExternal(url);
      return { action: 'deny' };
    });
    window.webContents.on('will-navigate', event => event.preventDefault());
    window.webContents.session.setPermissionRequestHandler((contents, permission, callback) => callback(false));
    window.on('close', event => { if (!quitting) { event.preventDefault(); void confirmClose(); } });
    handle('bootstrap', async () => { const result = await bridge.call('bootstrap'); savedConfig = result.config; startupLog('Local service ready');
      // Opt-in flag for unattended restarts; a normal launch never starts the server by itself.
      if (process.argv.includes('--start-server') && savedConfig.setup_complete)
        startServer().catch(error => { serverError = redact(error.message); startupLog('Server autostart failed: ' + error.message); });
      return result; });
    handle('state', getState); handle('start', startServer); handle('stop', stopServer);
    handle('saveConfig', saveConfig);
    handle('unsaved', draft => { unsavedDraft = draft || null; });
    handle('rotateToken', async () => { savedConfig = await bridge.call('rotate-token'); return savedConfig; });
    handle('addProfile', async () => { savedConfig = await bridge.call('add-profile'); return savedConfig; });
    handle('rotateProfileToken', async id => { savedConfig = await bridge.call('rotate-profile-token', { id }); return savedConfig; });
    handle('chooseWorkspace', async request => {
      const agent = agentFolder(request?.id), number = agentIndex(request?.id) + 1;
      const current = typeof request?.path === 'string' && request.path.trim() ? request.path : agent;
      const result = await dialog.showOpenDialog(window, { defaultPath: current, properties: ['openDirectory', 'createDirectory'], title: `Рабочая папка агента ${number}` });
      return result.canceled ? null : result.filePaths[0];
    });
    handle('records', kind => bridge.call('records', { kind })); handle('gallery', () => bridge.call('gallery'));
    handle('artifact', id => bridge.call('artifact', { id }));
    handle('openArtifact', async id => openPath(await bridge.call('artifact-path', { id })));
    handle('logs', () => bridge.call('logs'));
    handle('exportLogs', async () => {
      const result = await dialog.showSaveDialog(window, { defaultPath: 'AgentBox.log', filters: [{ name: 'Журнал', extensions: ['log'] }] });
      if (result.canceled) return false;
      await fs.writeFile(result.filePath, await bridge.call('logs'), 'utf8'); return true;
    });
    handle('probeBlender', request => bridge.call('probe-blender', request && typeof request === 'object' ? request : { id: request || 'default' }));
    handle('installBlenderFix', () => bridge.call('install-blender-fix'));
    handle('copy', text => { if (typeof text !== 'string' || text.length > 1000000) throw new Error('Некорректный текст'); clipboard.writeText(text); });
    handle('openWorkspace', async id => { const folder = agentFolder(id); await fs.mkdir(folder, { recursive: true }); await openPath(folder); });
    handle('openData', () => openPath(dataDirectory));
    handle('cancelJob', async id => {
      if (!server) throw new Error('Запустите сервер для отмены задания');
      const response = await fetch(`http://127.0.0.1:${runningConfig.port}/admin/cancel-job`, { method: 'POST',
        headers: { Authorization: 'Bearer ' + controlToken, 'Content-Type': 'application/json' },
        body: JSON.stringify({ job_id: id }), signal: AbortSignal.timeout(3000) });
      const result = await response.json(); if (!response.ok) throw new Error(result.error); return result;
    });
    handle('installBrowser', () => {
      if (installer) return;
      installerMessage = 'Подготовка загрузки Chromium…';
      window.webContents.send('agentbox:progress', installerMessage);
      const owned = spawnBackend(['--install-browser']); installer = owned;
      const progress = chunk => { const message = chunk.toString('utf8').replace(/\x1b\[[0-9;]*[A-Za-z]/g, '').trim(); if (!message) return; installerMessage = redact(message.slice(-500)); if (!window.isDestroyed()) window.webContents.send('agentbox:progress', installerMessage); };
      owned.stdout.on('data', progress); owned.stderr.on('data', progress);
      owned.on('error', error => { installerMessage = 'Ошибка установки. ' + redact(error.message); installer = null; if (!window.isDestroyed()) window.webContents.send('agentbox:progress', installerMessage); });
      owned.on('exit', code => { installer = null; installerMessage = code === 0 ? 'Chromium установлен' : 'Ошибка установки. ' + installerMessage;
        if (!window.isDestroyed()) window.webContents.send('agentbox:progress', installerMessage); });
    });
    handle('minimize', () => window.minimize()); handle('maximize', () => window.isMaximized() ? window.unmaximize() : window.maximize());
    handle('close', confirmClose);
    // Show the loading screen without waiting for Python imports or downloads.
    if (!process.argv.includes('--smoke-test')) window.show();
    await window.loadFile(path.join(__dirname, 'renderer', 'index.html'));
    if (process.argv.includes('--startup-check')) {
      const deadline = Date.now() + 30000;
      while (Date.now() < deadline) {
        if (savedConfig && await window.webContents.executeJavaScript('typeof state !== "undefined" && state.ready === true')) break;
        await delay(100);
      }
      await delay(700);
      const result = { ok: Boolean(savedConfig) && window.isVisible(), visible: window.isVisible(), readyMs: Date.now()-launchTime,
        renderer: await window.webContents.executeJavaScript('({loaded: Boolean(state.config), wizard: document.querySelector("#modal").open})') };
      await fs.writeFile(path.join(dataDirectory, 'startup-check.json'), JSON.stringify(result, null, 2));
      let startupImage;
      for (let attempt=0;attempt<3;attempt++) {
        try { startupImage=await window.webContents.capturePage(); break; }
        catch(error) { if(attempt===2)throw error; window.focus(); await delay(500); }
      }
      await fs.writeFile(path.join(dataDirectory, 'startup-check.png'), startupImage.toPNG());
      await confirmClose(); return;
    }
    // Runs the real renderer and IPC against isolated state, only when explicitly invoked for QA.
    if (process.argv.includes('--smoke-test')) {
      window.webContents.debugger.attach('1.3');
      await window.webContents.debugger.sendCommand('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-reduced-motion', value: 'reduce' }] });
      const script = await fs.readFile(path.join(__dirname, 'tests', 'smoke-renderer.js'), 'utf8');
      try {
        const result = await window.webContents.executeJavaScript(script);
        await fs.writeFile(path.join(dataDirectory, 'electron-smoke.json'), JSON.stringify(result, null, 2));
        const snapshotIndex = process.argv.indexOf('--snapshot-dir');
        if (snapshotIndex >= 0 && process.argv[snapshotIndex + 1]) {
          const destination = path.resolve(process.argv[snapshotIndex + 1]); await fs.mkdir(destination, { recursive: true });
          for (const page of ['overview','connections','tools','tasks','gallery','settings','logs']) {
            await window.webContents.executeJavaScript(`navigate(${JSON.stringify(page)}, true)`);
            await window.webContents.executeJavaScript('document.querySelector("#toast").hidden=true');
            await delay(700); await fs.writeFile(path.join(destination, page + '.png'), (await window.webContents.capturePage()).toPNG());
          }
          await window.webContents.executeJavaScript('navigate("gallery",true).then(()=>artifact(filteredGallery()[0].id))');
          await delay(400); await fs.writeFile(path.join(destination, 'image-viewer.png'), (await window.webContents.capturePage()).toPNG());
          const pointer=await window.webContents.executeJavaScript('setPreviewZoom(3);(()=>{const rect=document.querySelector("#preview-stage").getBoundingClientRect();return {x:Math.round(rect.x+rect.width/2),y:Math.round(rect.y+rect.height/2)}})()');
          await window.webContents.debugger.sendCommand('Input.dispatchMouseEvent',{type:'mousePressed',button:'left',buttons:1,clickCount:1,...pointer});
          await window.webContents.debugger.sendCommand('Input.dispatchMouseEvent',{type:'mouseMoved',buttons:1,x:pointer.x+35,y:pointer.y+30});
          await window.webContents.debugger.sendCommand('Input.dispatchMouseEvent',{type:'mouseReleased',button:'left',buttons:0,clickCount:1,x:pointer.x+35,y:pointer.y+30});
          const panned=await window.webContents.executeJavaScript('preview.y>0&&preview.drag===null&&!document.querySelector("#preview-stage").classList.contains("is-dragging")');
          if(!panned)throw new Error('Trusted mouse drag failed to pan the zoomed image');
          result.checks.push('Trusted mouse drag pans a zoomed image and releases pointer capture');
          await delay(100);await fs.writeFile(path.join(destination,'image-viewer-zoom.png'),(await window.webContents.capturePage()).toPNG());
          await window.webContents.executeJavaScript('resolveModal("cancel")');
          await window.webContents.executeJavaScript('setTheme("light",false)');
          for (const page of ['overview','settings','gallery']) {
            await window.webContents.executeJavaScript(`navigate(${JSON.stringify(page)}, true)`);
            await delay(700); await fs.writeFile(path.join(destination, page + '-light.png'), (await window.webContents.capturePage()).toPNG());
          }
          await window.webContents.executeJavaScript('setTheme("dark",false)');
          await window.webContents.executeJavaScript('window.qaLayoutDraft=structuredClone(state.draft);state.draft.agent_profiles.push({...state.draft.agent_profiles[0],id:"layout-long-profile",name:"Очень длинное название внешнего сервиса и его отдельного рабочего пространства",enabled:false});markDirty()');
          for (const [width,height] of [[1440,960],[1280,800],[1080,740]]) {
            window.setSize(width,height);
            for (const theme of ['dark', 'light']) {
              await window.webContents.executeJavaScript(`setTheme(${JSON.stringify(theme)},false)`);
              for (const page of ['overview','connections','tools','tasks','gallery','settings','logs','help']) {
                await window.webContents.executeJavaScript(`navigate(${JSON.stringify(page)},true)`);
                await delay(850);
                await window.webContents.executeJavaScript(`window.auditLayout(${JSON.stringify(width+' x '+height+' / '+theme+' / '+page)})`);
              }
              result.checks.push(`All eight pages have no overlaps or overflow at ${width} x ${height} in ${theme} theme`);
            }
          }
          await window.webContents.executeJavaScript('state.draft=window.qaLayoutDraft;delete window.qaLayoutDraft;markDirty()');
          await window.webContents.executeJavaScript('setTheme("dark",false);navigate("overview",true)');
          await delay(700); await fs.writeFile(path.join(destination, 'overview-compact.png'), (await window.webContents.capturePage()).toPNG());
          await window.webContents.executeJavaScript('setSidebar(true,false)');
          await delay(700); await fs.writeFile(path.join(destination, 'overview-sidebar-collapsed.png'), (await window.webContents.capturePage()).toPNG());
          for (const page of ['overview','connections','tools','tasks','gallery','settings','logs','help']) {
            await window.webContents.executeJavaScript(`navigate(${JSON.stringify(page)},true)`);await delay(850);
            await window.webContents.executeJavaScript(`window.auditLayout(${JSON.stringify('Collapsed sidebar / '+page)})`);
          }
          result.checks.push('All eight pages have no overlaps with the sidebar collapsed');
          await window.webContents.executeJavaScript('setSidebar(false,false);navigate("settings",true).then(()=>{state.draft.port++;markDirty();document.querySelector("[data-agent-field=model]").focus()})');
          await delay(850);
          const trayFits=await window.webContents.executeJavaScript('window.auditLayout("Focused select and save tray");document.querySelector("#save-tray").getBoundingClientRect().top>=document.querySelector("main").getBoundingClientRect().bottom');
          if(!trayFits)throw new Error('Save tray covers the scrolling content');
          result.checks.push('Save tray reserves its own space and cannot cover form fields');
          await fs.writeFile(path.join(destination,'settings-compact-save.png'),(await window.webContents.capturePage()).toPNG());
          await window.webContents.executeJavaScript('discard();openPalette()');await delay(600);
          await window.webContents.executeJavaScript('window.auditLayout("Command palette");document.querySelector("#palette").close()');
          result.checks.push('Command palette fits the minimum window');
          if (process.argv.includes('--motion-preview')) {
            const frames=path.join(destination,'motion-frames');await fs.mkdir(frames,{recursive:true});
            window.setSize(1280,800);
            await window.webContents.executeJavaScript('polling=true;setSidebar(true,false);navigate("overview",true).then(()=>{state.live.usage.total.requests=1842;state.live.usage.total.input_tokens=58200;state.live.usage.total.output_tokens=21700;state.live.usage.total.busy_seconds=3723;updateOverview()})');
            let index=0;
            const capture=async count=>{for(let n=0;n<count;n++){await delay(55);await fs.writeFile(path.join(frames,String(index++).padStart(3,'0')+'.png'),(await window.webContents.capturePage()).toPNG());}};
            await capture(16);
            await window.webContents.executeJavaScript('navigate("gallery",true)');await capture(14);
            await window.webContents.executeJavaScript('state.galleryView="tiles";renderGalleryResults()');await capture(16);
            await window.webContents.executeJavaScript('state.galleryView="masonry";renderGalleryResults()');await capture(16);
            result.checks.push('Native frames captured for a motion preview using isolated test data');
          }
        }
        await fs.writeFile(path.join(dataDirectory, 'electron-smoke.json'), JSON.stringify(result, null, 2));
      } catch (error) {
        await fs.writeFile(path.join(dataDirectory, 'electron-smoke.json'), JSON.stringify({ ok: false, error: error.stack }));
      }
      window.webContents.debugger.detach();
      await stopServer(); unsavedDraft = null; await confirmClose();
    }
  }).catch(async error => {
    startupLog('Startup failed: ' + error.message);
    await dialog.showMessageBox({ type: 'error', title: 'AgentBox', message: error.message });
    bridge?.close(); app.exit(1);
  });
}
app.on('before-quit', event => { if (!quitting && window && !window.isDestroyed()) { event.preventDefault(); void confirmClose(); } });
