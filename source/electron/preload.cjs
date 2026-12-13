const { contextBridge, ipcRenderer } = require('electron');
// The renderer gets named operations, never Node, filesystem or raw IPC access.
const calls = ['bootstrap', 'state', 'start', 'stop', 'saveConfig', 'chooseWorkspace', 'rotateToken', 'addProfile', 'rotateProfileToken',
  'records', 'gallery', 'artifact', 'openArtifact', 'logs', 'exportLogs', 'probeBlender', 'installBlenderFix',
  'installBrowser', 'cancelJob', 'copy', 'openWorkspace', 'openData', 'minimize', 'maximize', 'close', 'unsaved'];
const api = Object.fromEntries(calls.map(name => [name, payload => ipcRenderer.invoke('agentbox:' + name, payload)]));
api.onProgress = callback => {
  const listener = (_, value) => callback(value);
  ipcRenderer.on('agentbox:progress', listener);
  return () => ipcRenderer.removeListener('agentbox:progress', listener);
};
api.onDiscard = callback => {
  const listener = () => callback(); ipcRenderer.on('agentbox:discard', listener);
  return () => ipcRenderer.removeListener('agentbox:discard', listener);
};
contextBridge.exposeInMainWorld('agentbox', Object.freeze(api));
