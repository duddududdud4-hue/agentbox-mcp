const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const { PythonBridge } = require('../bridge.cjs');

test('private bridge validates settings, persists configuration and handles concurrent requests', async t => {
  const directory = await fs.mkdtemp(path.join(os.tmpdir(), 'AgentBoxBridge-'));
  const root = path.resolve(__dirname, '../..');
  const bridge = new PythonBridge(process.env.AGENTBOX_PYTHON || 'python', ['-u', path.join(root, 'electron_backend.py')], {
    cwd: root, env: { ...process.env, AGENTBOX_DATA_DIR: directory, PYTHONUTF8: '1', PYTHONIOENCODING: 'utf-8' }
  });
  t.after(async () => {
    bridge.close();
    await new Promise(resolve => { if (bridge.process.exitCode !== null) resolve(); else bridge.process.once('exit', resolve); });
    await fs.rm(directory, { recursive: true, force: true });
  });
  const original = await bridge.call('bootstrap');
  assert.equal(original.tools.length, 85);
  assert.match(original.master_prompt, /quality_mode="thorough"/);
  assert.equal(original.config.setup_complete, false);
  const before = await fs.readFile(path.join(directory, 'config.json'), 'utf8');
  await assert.rejects(bridge.call('save-config', { port: 1 }), /порт/);
  assert.equal(await fs.readFile(path.join(directory, 'config.json'), 'utf8'), before);
  const saved = await bridge.call('save-config', { workspace: path.join(directory, 'main'), setup_complete: true, access_mode: 'code', disabled_tools: ['run_command'] });
  assert.equal(saved.access_mode, 'code');
  const profileConfig = await bridge.call('add-profile');
  profileConfig.agent_profiles[0].name = 'Второй сервис';
  const named = await bridge.call('save-config', profileConfig);
  assert.equal(named.agent_profiles[0].name, 'Второй сервис');
  assert.equal(named.agent_name, 'Агент 1');
  await assert.rejects(bridge.call('save-config', { ...named, agent_profiles: [{ ...named.agent_profiles[0], workspace: '  ' }] }), /Агент 2: задайте рабочую папку/);
  await assert.rejects(bridge.call('save-config', { ...named, workspace: '' }), /Агент 1: задайте рабочую папку/);
  await assert.rejects(bridge.call('save-config', { ...named, agent_profiles: [] }), /Список агентов изменился/);
  await assert.rejects(bridge.call('save-config', { ...named, agent_profiles: [{ ...named.agent_profiles[0], blender_port: null }] }), /Агент 2: порт Blender: введите число/);
  const shared = await bridge.call('save-config', { ...named, agent_name: 'Первый', agent_profiles: [{ ...named.agent_profiles[0], workspace: named.workspace }] });
  assert.equal(shared.agent_profiles[0].workspace, shared.workspace, 'Two agents may use one folder');
  assert.equal(shared.agent_name, 'Первый');
  const stateWithNames = await bridge.call('state');
  assert.deepEqual(stateWithNames.usage.profiles.map(p => p.name), ['Первый', 'Второй сервис']);
  const [records, state, second] = await Promise.all([bridge.call('records', { kind: 'task' }), bridge.call('state'), bridge.call('bootstrap')]);
  assert.deepEqual(records, []);
  assert.equal(second.config.disabled_tools[0], 'run_command');
  assert.ok(state.toolCount < 85);
  const rotated = await bridge.call('rotate-token');
  assert.notEqual(rotated.bearer_token, original.config.bearer_token);
  assert.equal(rotated.access_mode, 'code');
  await assert.rejects(bridge.call('artifact-path', { id: 'not-registered' }), /не найдена/);
});
