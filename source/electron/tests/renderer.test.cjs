const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function renderer() {
  const requests = [];
  const nodes = new Map();
  const document = {
    querySelector(selector) {
      if (!nodes.has(selector)) nodes.set(selector, { innerHTML: '', textContent: '', open:false,
        classList:{add(){},remove(){},toggle(){}},style:{},dataset:{},setAttribute(){},removeAttribute(){},
        showModal(){this.open=true;},close(){this.open=false;},focus(){},scrollIntoView(){},addEventListener() {} });
      return nodes.get(selector);
    },
    addEventListener() {}, querySelectorAll() { return []; }
  };
  const agentbox = {
    onProgress() {}, onDiscard() {},
    state() { return Promise.resolve({running:false,stopping:false,runtime:{status:'stopped'}}); },
    records(kind) { return new Promise(resolve => requests.push({ kind, resolve })); },
    artifact(id) { return new Promise(resolve => requests.push({ id, resolve })); }
  };
  const context = vm.createContext({ document, window: { agentbox, matchMedia: () => ({ matches: false }) },
    setTimeout, clearTimeout, structuredClone, console });
  const source = fs.readFileSync(path.join(__dirname, '../renderer/renderer.js'), 'utf8');
  vm.runInContext(source.replace('void init();', ''), context);
  vm.runInContext("state.page='tasks';state.kind='task';", context);
  return { requests, nodes, run: code => vm.runInContext(code, context) };
}

test('late task response cannot replace the selected job tab', async () => {
  const app = renderer();
  const taskRequest = app.run('refreshPage()');
  app.run("state.kind='job'");
  const jobRequest = app.run('refreshPage()');
  app.requests[1].resolve([{ id: 'job-1', title: 'Current job', status: 'done' }]);
  await jobRequest;
  app.requests[0].resolve([{ id: 'task-1', title: 'Stale task', status: 'active' }]);
  await taskRequest;
  assert.equal(app.run('state.records[0].id'), 'job-1');
  assert.match(app.nodes.get('#record-list').innerHTML, /Current job/);
  assert.doesNotMatch(app.nodes.get('#record-list').innerHTML, /Stale task/);
});

test('older refresh cannot overwrite newer data on the same history tab', async () => {
  const app = renderer();
  const first = app.run('refreshPage()');
  const second = app.run('refreshPage()');
  app.requests[1].resolve([{ id: 'new', title: 'Latest', status: 'done' }]);
  await second;
  app.requests[0].resolve([{ id: 'old', title: 'Older', status: 'running' }]);
  await first;
  assert.equal(app.run('state.records[0].id'), 'new');
});

test('background polling does not supersede the data read awaited by navigation', async () => {
  const app=renderer();
  app.run("state.config={};showDownload=()=>{};");
  const navigationRead=app.run('refreshPage()');
  const polling=app.run('refresh()');
  await polling;
  assert.equal(app.requests.length,1,'Polling must share the current page read');
  app.requests[0].resolve([{id:'task-visible',title:'Visible after navigation',status:'complete'}]);
  await navigationRead;
  assert.equal(app.run('state.records[0].id'),'task-visible');
  assert.match(app.nodes.get('#record-list').innerHTML,/Visible after navigation/);
});

test('settings switches include their accessible labels', () => {
  const app = renderer();
  app.run('state.draft={auth_enabled:true}');
  assert.match(app.run("switchRow('auth_enabled','Требовать авторизацию','OAuth')"), /aria-label="Требовать авторизацию"/);
});

test('a pending button action runs once and can run again after completion', async () => {
  const app=renderer();
  app.run("let calls=0, finish; const button={dataset:{},isConnected:false,classList:{remove(){}},removeAttribute(){}};");
  const first=app.run('perform(()=>{calls++;return new Promise(resolve=>finish=resolve);},button)');
  await app.run('perform(()=>{calls++;},button)');
  assert.equal(app.run('calls'),1);
  app.run('finish()');await first;
  assert.equal(app.run('button.dataset.pending'),undefined);
  await app.run('perform(()=>{calls++;},button)');
  assert.equal(app.run('calls'),2);
});

test('a late artifact response cannot replace the newly selected image', async () => {
  const app=renderer();app.run("state.gallery=[{id:'first'},{id:'second'}]");
  const first=app.run("artifact('first')"), second=app.run("artifact('second')");
  app.requests[1].resolve({id:'second',title:'Current image'});await second;
  app.requests[0].resolve({id:'first',title:'Stale image'});await first;
  assert.equal(app.run('preview.record.id'),'second');
  assert.match(app.nodes.get('#modal').innerHTML,/Current image/);
  assert.doesNotMatch(app.nodes.get('#modal').innerHTML,/Stale image/);
});

test('closing a loading preview prevents the response from reopening it', async () => {
  const app=renderer();const pending=app.run("artifact('image')");
  app.run("resolveModal('cancel')");app.requests[0].resolve({id:'image',title:'Closed image'});await pending;
  assert.equal(app.nodes.get('#modal').open,false);
  assert.equal(app.run('preview.record'),null);
  assert.equal(app.run('preview.id'),null);
});

test('connections view exposes Authorization header and Bearer value for header-based MCP clients', () => {
  const app=renderer();
  app.run("state.info={master_prompt:''};state.config={agent_name:'Агент 1',agent_enabled:true,bearer_token:'mcp_sec_test123',port:8765,agent_profiles:[]};state.live={runtime:{public_url:'https://pc.tail1.ts.net'}};");
  const html=app.run('connections()');
  assert.match(html,/data-action="copy-auth-header"/);
  assert.match(html,/data-action="copy-auth-value"/);
  assert.match(html,/value="Authorization"/);
  assert.match(html,/value="Bearer mcp_sec_test123"/);
});
