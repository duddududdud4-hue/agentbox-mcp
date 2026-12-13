"""Real HTTP concurrency, OAuth isolation, background inheritance and measured usage."""
import asyncio
import json
import time
from dataclasses import replace
from urllib.parse import urlencode, parse_qs, urlparse
import httpx
import pytest
import runtime
import tools
import job_manager
from agent_profiles import use_profile
from app_config import AppConfig
from state_store import ToolFailure
from oauth import OAuthManager
from usage_stats import summary, union_seconds
from test_transport_lifecycle import running_app
from test_oauth_recovery import request, registration, CALLBACK, VERIFIER


@pytest.fixture
def config(tmp_path):
    a, b = tmp_path / 'first', tmp_path / 'second'
    a.mkdir(); b.mkdir()
    cfg = AppConfig(workspace=str(a), access_mode='code', bearer_token='first-private-token',
        agent_profiles=[dict(id='second', name='Second', token='second-private-token', enabled=True,
            workspace=str(b), access_mode='code', blender_host='127.0.0.1', blender_port=9877, model='sonnet-5.5')])
    runtime.initialize(cfg, tmp_path / 'data')
    yield cfg
    if runtime.jobs:
        runtime.jobs.close(); runtime.jobs.pool.shutdown(wait=True); runtime.jobs = None


def test_concurrent_clients_same_url_have_separate_files_tasks_and_usage(config):
    async def check():
        async with running_app(config) as (_, base):
            async with httpx.AsyncClient(base_url=base, timeout=15) as client:
                async def call(token, name, args={}):
                    response = await client.post('/mcp', headers={'Authorization':'Bearer '+token},
                        json={'jsonrpc':'2.0', 'id':1, 'method':'tools/call', 'params':{'name':name,'arguments':args}})
                    assert response.status_code == 200
                    return response.json()['result']
                tokens = [config.bearer_token, config.agent_profiles[0]['token']]
                tasks = await asyncio.gather(*(call(token, 'start_task', {'title': 'Private', 'brief': token[:6]}) for token in tokens))
                ids = [item['structuredContent']['data']['id'] for item in tasks]
                for index, token in enumerate(tokens):
                    own = await call(token, 'get_task_context', {'task_id':ids[index]})
                    assert not own.get('isError')
                    foreign = await call(token, 'get_task_context', {'task_id':ids[1-index]})
                    assert foreign['isError'] and foreign['structuredContent']['error']['code'] == 'not_found'
                results = await asyncio.gather(*(call(token,'write_file',{'path':'same.txt','content':str(i)}) for i,token in enumerate(tokens)))
                assert not any(r.get('isError') for r in results)
                for i, p in enumerate([config.workspace,config.agent_profiles[0]['workspace']]):
                    assert (__import__('pathlib').Path(p)/'same.txt').read_text() == str(i)
                # Like Claude Code, an agent may open another folder by its full path.
                shared_read = await call(tokens[1], 'read_file', {'path':config.workspace+'/same.txt'})
                assert not shared_read.get('isError') and '0' in shared_read['content'][0]['text']
                denied = await call(tokens[1], 'start_job', {'tool_name':'execute_blender_code','arguments':{'code':'pass'}})
                assert denied['isError']
                rejected = await client.post('/mcp', headers={'Authorization':'Bearer invalid'},json={'jsonrpc':'2.0','id':1,'method':'tools/list'})
                assert rejected.status_code == 401
                for i, profile in enumerate(('default','second')):
                    with use_profile(profile):
                        stats = summary(runtime.store())
                        assert stats['requests'] >= 4 and stats['input_tokens'] > 0
                        assert stats['models']['sonnet-5.5' if i else 'opus-5.5']['requests'] == stats['requests']
    asyncio.run(check())


def test_jobs_keep_profile_context_and_reject_other_profiles(config):
    from server import create_mcp_app
    create_mcp_app(config.bearer_token, config=config)
    with use_profile('second'):
        job = job_manager.start_job('write_file', {'path':'background.txt','content':'second'}, operation_id='same-id')
    deadline = time.monotonic()+8
    while time.monotonic()<deadline:
        with use_profile('second'):
            status = job_manager.get_job_status(job['id'])
        if status['status'] in ('complete','failed'): break
        time.sleep(.02)
    assert status['status'] == 'complete'
    with pytest.raises(ToolFailure): job_manager.get_job_status(job['id'])
    assert not (__import__('pathlib').Path(config.workspace)/'background.txt').exists()
    assert (__import__('pathlib').Path(config.agent_profiles[0]['workspace'])/'background.txt').read_text() == 'second'


def test_tool_catalogs_and_background_permissions_follow_profile(config):
    config.agent_profiles[0]['access_mode']='blender'
    async def check():
        async with running_app(config) as (_,base):
            async with httpx.AsyncClient(base_url=base,timeout=15) as client:
                catalogs=[]
                for token in (config.bearer_token,config.agent_profiles[0]['token']):
                    response=await client.post('/mcp',headers={'Authorization':'Bearer '+token},json={'jsonrpc':'2.0','id':1,'method':'tools/list'})
                    catalogs.append({t['name'] for t in response.json()['result']['tools']})
                assert 'write_file' in catalogs[0] and 'execute_blender_code' not in catalogs[0]
                assert 'execute_blender_code' in catalogs[1] and 'write_file' not in catalogs[1]
                response=await client.post('/mcp',headers={'Authorization':'Bearer '+config.agent_profiles[0]['token']},
                    json={'jsonrpc':'2.0','id':2,'method':'tools/call','params':{'name':'start_job','arguments':{'tool_name':'write_file','arguments':{'path':'forbidden.txt','content':'bad'}}}})
                result=response.json()['result']
                assert result['isError'] and result['structuredContent']['error']['code']=='tool_not_allowed'
    asyncio.run(check())


def test_oauth_refresh_keeps_profile_across_restart_and_rotation(config):
    async def check():
        manager = OAuthManager(config.bearer_token)
        manager.clients['registered'] = registration('registered')
        manager.store.put('oauth_client', {'client':manager.clients['registered']}, 'registered')
        scope, params = request('registered', method='POST')
        page_scope = dict(scope, method='GET')
        page = await manager.handle_authorize(page_scope)
        assert 'выбранного профиля'.encode() in page.body
        first_info=json.loads((await manager.handle_userinfo()).body)
        second_info=json.loads((await manager.handle_userinfo('second')).body)
        assert first_info['sub'] != second_info['sub'] and second_info['name']=='Second'
        approved = await manager.handle_authorize(scope, params|{'server_token':config.agent_profiles[0]['token']})
        code = parse_qs(urlparse(approved.headers['location']).query)['code'][0]
        issued = await manager.handle_token(scope, urlencode(dict(grant_type='authorization_code',code=code,
            client_id='registered',redirect_uri=CALLBACK,code_verifier=VERIFIER)).encode())
        result=json.loads(issued.body)
        assert result['access_token'] == config.agent_profiles[0]['token']
        restarted=OAuthManager(config.bearer_token)
        refreshed=await restarted.handle_token(scope, urlencode(dict(grant_type='refresh_token',refresh_token=result['refresh_token'],client_id='registered')).encode())
        assert json.loads(refreshed.body)['access_token'] == config.agent_profiles[0]['token']
        config.agent_profiles[0]['token']='rotated-token'
        invalid=await restarted.handle_token(scope, urlencode(dict(grant_type='refresh_token',refresh_token=json.loads(refreshed.body)['refresh_token'],client_id='registered')).encode())
        assert invalid.status_code==400
        assert restarted.resolve_identity(config.bearer_token)=='default'
    asyncio.run(check())


def test_profiles_cannot_share_blender_but_can_share_workspace(config):
    config.access_mode='blender';config.agent_profiles[0]['access_mode']='blender'
    config.agent_profiles[0]['blender_port']=config.blender_port
    with pytest.raises(ValueError,match='Агентам 1 и 2 нужны разные экземпляры'):config.validate()
    config.agent_profiles[0]['blender_port']=9877
    config.agent_profiles[0]['workspace']=config.workspace
    config.validate()
    config.agent_profiles[0]['workspace']=config.workspace+'/inside'
    config.validate()
    # A disabled agent does not reserve its Blender endpoint.
    config.agent_profiles[0]['blender_port']=config.blender_port
    config.agent_profiles[0]['enabled']=False
    config.validate()


def test_validation_names_the_agent_and_rejects_empty_numbers(config):
    config.agent_profiles[0]['blender_port']=None
    with pytest.raises(ValueError,match='Агент 2: порт Blender: введите число'):config.validate()
    config.agent_profiles[0]['blender_port']=9877
    config.port=None
    with pytest.raises(ValueError,match='Порт MCP: введите число'):config.validate()
    config.port=8765
    config.agent_name=' '
    with pytest.raises(ValueError,match='Агент 1: название'):config.validate()


def test_agent_one_can_be_disabled_like_any_other_agent(config):
    from agent_profiles import authenticate, profiles
    config.agent_name='Notion'
    config.agent_enabled=False
    config.validate()
    assert [p['name'] for p in profiles(config)] == ['Notion', 'Second']
    assert authenticate(config, config.bearer_token) is None
    assert authenticate(config, config.agent_profiles[0]['token']) == 'second'
    manager = OAuthManager(config.bearer_token)
    assert manager.resolve_identity(config.bearer_token) is None and manager.profile_token('default') == ''
    assert manager.resolve_identity(config.agent_profiles[0]['token']) == 'second'
    config.agent_profiles[0]['enabled']=False
    with pytest.raises(ValueError,match='хотя бы одного агента'):config.validate()
    config.agent_profiles[0]['enabled']=True
    config.auth_enabled=False
    with pytest.raises(ValueError,match='включите авторизацию'):config.validate()


def test_agents_share_one_workspace_without_losing_parallel_edits(config, tmp_path):
    import threading
    from pathlib import Path
    shared = tmp_path / 'shared'
    runtime.apply_workspaces({'default': str(shared), 'second': str(shared)})
    with use_profile('second'):
        tools.write_file('notes.txt', 'START\nEND\n')
    assert (shared / 'notes.txt').read_text() == 'START\nEND\n'
    with use_profile('default'):
        assert 'START' in tools.read_file('notes.txt')
    errors = []
    def edit(profile, count):
        with use_profile(profile):
            for index in range(count):
                result = tools.edit_file('notes.txt', 'END', f'{profile}-{index}\nEND')
                if not result.startswith('Successfully'):
                    errors.append(result)
    threads = [threading.Thread(target=edit, args=(profile, 25)) for profile in ('default', 'second')]
    for thread in threads: thread.start()
    for thread in threads: thread.join(10)
    content = Path(shared, 'notes.txt').read_text()
    assert not errors
    assert all(f'{profile}-{index}' in content for profile in ('default', 'second') for index in range(25))


def test_busy_time_merges_parallel_intervals():
    assert union_seconds([(10,20),(15,25),(30,35)])==20


def test_busy_first_agent_does_not_block_second_job_pool(config):
    import threading
    config.max_jobs=1
    from server import create_mcp_app
    create_mcp_app(config.bearer_token,config=config)
    started,release,completed=threading.Event(),threading.Event(),threading.Event()
    def slow():
        started.set(); release.wait(5); return {'done':True}
    def fast():
        completed.set(); return {'done':True}
    runtime.tool_registry.update(slow=slow,fast=fast)
    runtime.tool_groups.update(slow='code',fast='code')
    try:
        job_manager.start_job('slow',{})
        assert started.wait(2)
        with use_profile('second'):job_manager.start_job('fast',{})
        assert completed.wait(2), 'Second agent must have its own workers'
    finally:
        release.set()


def test_full_access_for_all_profiles_and_live_workspaces(config, tmp_path):
    from pathlib import Path
    config.access_mode = config.agent_profiles[0]['access_mode'] = 'full'
    config.validate()
    new = {'default': str(tmp_path / 'new-first'), 'second': str(tmp_path / 'new-second')}
    async def check():
        async with running_app(config, control_token='private-workspace-control') as (_, base):
            stores = runtime.base_store(), runtime._profile_stores['second']
            runtime.public_url = 'https://preserve-tunnel.example'
            async with httpx.AsyncClient(base_url=base, timeout=15) as client:
                async def call(token, name, arguments):
                    result = await client.post('/mcp', headers={'Authorization': 'Bearer '+token},
                        json={'jsonrpc':'2.0','id':1,'method':'tools/call','params':{'name':name,'arguments':arguments}})
                    assert result.status_code == 200
                    return result.json()['result']
                tokens = [config.bearer_token, config.agent_profiles[0]['token']]
                tasks = []
                for token in tokens:
                    result = await client.post('/mcp',headers={'Authorization':'Bearer '+token},
                        json={'jsonrpc':'2.0','id':1,'method':'tools/list'})
                    names = {t['name'] for t in result.json()['result']['tools']}
                    assert {'desktop_click','desktop_type','focus_window','write_file','execute_blender_code'} <= names
                    assert not (await call(token, 'list_processes', {'limit': 1}))['isError']
                    tasks.append((await call(token, 'start_task', {'title':'Preserved task','brief':'Keep history across workspace changes'}))['structuredContent']['data']['id'])
                payload = {'workspaces': new}
                for token in tokens:
                    assert (await client.post('/admin/apply-workspaces',headers={'Authorization':'Bearer '+token},json=payload)).status_code == 401
                headers = {'Authorization':'Bearer private-workspace-control'}
                rejected = await client.post('/admin/apply-workspaces', headers=headers,
                    json={'workspaces': {'unknown-agent':config.workspace+'/nested'}})
                assert rejected.status_code == 400 and not Path(config.workspace, 'nested').exists()
                rejected = await client.post('/admin/apply-workspaces', headers=headers, json={'workspaces': {'second': '  '}})
                assert rejected.status_code == 400
                assert runtime.base_config().workspace == config.workspace
                response = await client.post('/admin/apply-workspaces',headers=headers,json=payload)
                assert response.status_code == 200 and response.json()['workspaces'] == new
                assert runtime.base_store() is stores[0] and runtime._profile_stores['second'] is stores[1]
                assert runtime.public_url == 'https://preserve-tunnel.example'
                assert (await client.get('/admin/state',headers=headers)).json()['workspace'] == new['default']
                for i, token in enumerate(tokens):
                    assert not (await call(token, 'write_file', {'path':'live.txt','content':str(i)}))['isError']
                    assert not (await call(token, 'get_task_context', {'task_id':tasks[i]}))['isError']
                assert Path(new['default'],'live.txt').read_text() == '0'
                assert Path(new['second'],'live.txt').read_text() == '1'
                assert not Path(config.workspace,'live.txt').exists()
                old_folder = await call(tokens[1], 'write_file', {'path':config.agent_profiles[0]['workspace']+'/old.txt','content':'still reachable'})
                assert not old_folder['isError']
                assert Path(config.agent_profiles[0]['workspace'],'old.txt').read_text() == 'still reachable'
                # Both agents switch to one shared folder while the server keeps running.
                shared = str(tmp_path / 'shared-live')
                response = await client.post('/admin/apply-workspaces',headers=headers,json={'workspaces':{'default':shared,'second':shared}})
                assert response.status_code == 200 and set(response.json()['workspaces'].values()) == {shared}
                assert not (await call(tokens[0], 'write_file', {'path':'from-first.txt','content':'first'}))['isError']
                read = await call(tokens[1], 'read_file', {'path':'from-first.txt'})
                assert not read['isError'] and 'first' in read['content'][0]['text']
                assert runtime.base_store() is stores[0] and runtime._profile_stores['second'] is stores[1]
    asyncio.run(check())


def test_inflight_call_and_queued_job_keep_original_workspace(config, tmp_path):
    import threading
    from pathlib import Path
    from tool_bridge import async_tool
    from server import create_mcp_app
    config.max_jobs = 1
    create_mcp_app(config.bearer_token, config=config)
    began, release = threading.Event(), threading.Event()
    def delayed_write():
        first = runtime.config().workspace
        began.set()
        assert release.wait(5)
        assert runtime.config().workspace == first
        tools.write_file('inflight.txt','original')
        return first
    async def check_call():
        with use_profile('second'):
            pending = asyncio.create_task(async_tool(delayed_write, 'code')())
        await asyncio.to_thread(began.wait, 2)
        assert began.is_set()
        runtime.apply_workspaces({'second':str(tmp_path/'live-second')})
        release.set()
        assert not (await pending).isError
    try:
        asyncio.run(check_call())
        assert Path(config.agent_profiles[0]['workspace'],'inflight.txt').read_text() == 'original'
        assert not (tmp_path/'live-second/inflight.txt').exists()
        began.clear();release.clear()
        runtime.tool_registry['delayed_write'] = delayed_write
        runtime.tool_groups['delayed_write'] = 'code'
        with use_profile('second'):
            first = job_manager.start_job('delayed_write', {})
            assert began.wait(2)
            queued = job_manager.start_job('write_file', {'path':'queued.txt','content':'old queue'})
        manager = runtime.jobs
        runtime.apply_workspaces({'second':str(tmp_path/'newest-second')})
        assert runtime.jobs is manager
        release.set()
        deadline = time.monotonic()+5
        while time.monotonic()<deadline:
            with use_profile('second'):
                records = [runtime.store().get('job', j['id']) for j in (first, queued)]
            if all(r['status'] == 'complete' for r in records):break
            time.sleep(.02)
        assert all(r['status'] == 'complete' for r in records), records
        assert (tmp_path/'live-second/queued.txt').read_text() == 'old queue'
        assert not (tmp_path/'newest-second/queued.txt').exists()
        with use_profile('second'):tools.write_file('fresh.txt','new request')
        assert (tmp_path/'newest-second/fresh.txt').read_text() == 'new request'
    finally:
        release.set()
