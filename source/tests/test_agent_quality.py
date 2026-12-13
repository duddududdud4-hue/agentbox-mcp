"""Critical quality paths: evidence invalidation, scoped rules, real analysis and job recovery."""
import asyncio
import time
import pytest
import runtime
import tools
import task_tools
import code_agent
import job_manager
from app_config import AppConfig
from state_store import ToolFailure
from server import create_mcp_app, get_active_tools


@pytest.fixture
def workspace(tmp_path):
    if runtime.jobs:
        runtime.jobs.close()
        runtime.jobs = None
    config = AppConfig(workspace=str(tmp_path), access_mode='full', bearer_token='isolated-test-token')
    runtime.initialize(config, tmp_path / 'data')
    tools.DEFAULT_WORKSPACE = str(tmp_path)
    yield tmp_path, config
    if runtime.jobs:
        runtime.jobs.pool.shutdown(wait=True)
        runtime.jobs = None


def test_criteria_gate_file_changes_and_concurrent_updates(workspace):
    root, _ = workspace
    file = root / 'result.py'
    file.write_text('value = 1\n', encoding='utf-8')
    task = task_tools.start_task('Code', 'Keep value correct', requirements=['value is 1'], tracked_files=['result.py'])
    criterion = task['criteria'][0]['id']
    with pytest.raises(ToolFailure) as caught:
        task_tools.update_task_context(task['id'], status='complete')
    assert caught.value.code == 'criteria_unverified'
    task_tools.record_task_check(task['id'], criterion, 'passed', file_paths=['result.py'], notes='Read result: value = 1')
    context = task_tools.get_task_context(task['id'])
    assert context['completion_ready']
    task_tools.update_task_context(task['id'], status='complete', expected_revision=context['revision'])
    with pytest.raises(ToolFailure) as caught:
        task_tools.update_task_context(task['id'], facts=['stale overwrite'], expected_revision=context['revision'])
    assert caught.value.code == 'context_changed'
    file.write_text('value = 2\n', encoding='utf-8')
    context = task_tools.get_task_context(task['id'])
    assert context['status'] == 'active' and context['criteria'][0]['status'] == 'unverified'
    assert context['file_changes'][0]['path'] == str(file)
    with pytest.raises(ToolFailure):
        task_tools.update_task_context(task['id'], status='complete')


def test_facts_keep_their_sources_until_explicitly_rechecked(workspace):
    root, _ = workspace
    source = root / 'lib.py'
    source.write_text('def double(x): return x * 2\n', encoding='utf-8')
    task = task_tools.start_task('Facts', 'Check double', requirements=['double(2) == 4'], tracked_files=['lib.py'])
    saved = task_tools.update_task_context(task['id'], facts=['double returns x * 2'])
    assert saved['facts_status'] == 'current' and not saved['facts_stale']
    source.write_text('def double(x): return x * 3\n', encoding='utf-8')
    context = task_tools.get_task_context(task['id'])
    assert context['facts'] == ['double returns x * 2']
    assert context['facts_status'] == 'needs_review' and context['facts_stale']
    assert context['facts_stale_reasons'] == [str(source)]
    task_tools.record_task_check(task['id'], task['criteria'][0]['id'], 'failed',
                                 file_paths=['lib.py'], notes='Now returns 6')
    task_tools.update_task_context(task['id'], next_step='Fix multiplication')
    assert task_tools.get_task_context(task['id'])['facts_stale']
    assert next(t for t in task_tools.list_tasks()['tasks'] if t['id'] == task['id'])['facts_stale']
    task_tools.update_task_context(task['id'], facts=['double returns x * 3'])
    context = task_tools.get_task_context(task['id'])
    assert context['facts_status'] == 'current' and not context['facts_stale']
    source.unlink()
    assert task_tools.get_task_context(task['id'])['facts_stale']


@pytest.mark.parametrize('status', ['active', 'waiting', 'complete', 'cancelled'])
def test_partial_context_updates_preserve_status_and_next_step(workspace, status):
    task = task_tools.start_task('Partial update', 'Preserve existing context')
    task_tools.update_task_context(task['id'], status=status, next_step='Review actual files',
                                   facts=['Original fact'], assumptions=['Original assumption'])
    saved = task_tools.update_task_context(task['id'], facts=['Updated fact'])
    assert saved['status'] == status and saved['next_step'] == 'Review actual files'
    assert saved['assumptions'] == ['Original assumption']
    saved = task_tools.update_task_context(task['id'], status=None, next_step=None)
    assert saved['status'] == status and saved['next_step'] == 'Review actual files'
    saved = task_tools.update_task_context(task['id'], next_step='', facts=[])
    assert saved['status'] == status and saved['next_step'] == '' and saved['facts'] == []
    saved = task_tools.update_task_context(task['id'], status='active')
    assert saved['status'] == 'active'


def test_partial_update_cannot_keep_complete_with_unverified_criteria(workspace):
    root, _ = workspace
    file = root / 'result.py'
    file.write_text('value = 1\n', encoding='utf-8')
    task = task_tools.start_task('Complete', 'Check result', requirements=['value = 1'], tracked_files=['result.py'])
    task_tools.record_task_check(task['id'], task['criteria'][0]['id'], 'passed',
                                 notes='Read value = 1', file_paths=['result.py'])
    task_tools.update_task_context(task['id'], status='complete', next_step='Saved step')
    file.write_text('value = 2\n', encoding='utf-8')
    with pytest.raises(ToolFailure) as caught:
        task_tools.update_task_context(task['id'], next_step='Should not be saved')
    assert caught.value.code == 'criteria_unverified'
    assert runtime.store().get('task', task['id'])['next_step'] == 'Saved step'
    saved = task_tools.update_task_context(task['id'], status='active', next_step='Recheck')
    assert saved['status'] == 'active'


def test_scene_facts_and_legacy_facts_need_review_without_contacting_blender(workspace, monkeypatch):
    import blender_agent
    def forbidden_probe(*args, **kwargs):
        pytest.fail('Default fact observation must not contact Blender')
    monkeypatch.setattr(blender_agent, 'get_blender_context', forbidden_probe)
    task = task_tools.start_task('Scene facts', 'Observe scene', kind='blender')
    task_tools.update_task_context(task['id'], facts=['camera exists'], scene_revision='a' * 64)
    assert task_tools.get_task_context(task['id'])['facts_status'] == 'current'
    runtime.store().put('operation', {'status': 'complete', 'result': {'scene_revision': 'b' * 64}}, task_id=task['id'])
    context = task_tools.get_task_context(task['id'])
    assert context['facts_stale'] and context['facts_stale_reasons'] == ['scene_revision']
    task_tools.update_task_context(task['id'], facts=['camera moved'])
    assert task_tools.get_task_context(task['id'])['facts_status'] == 'current'
    legacy = task_tools.start_task('Legacy', 'Old facts')
    runtime.store().mutate('task', legacy['id'], lambda t: dict(t, facts=['old unbound claim']))
    assert task_tools.get_task_context(legacy['id'])['facts_status'] == 'unverified'


def test_facts_respect_access_profile(workspace, monkeypatch):
    root, config = workspace
    source = root / 'secret.py'
    source.write_text('value = 1\n', encoding='utf-8')
    task = task_tools.start_task('Profile', 'Observe file', tracked_files=['secret.py'])
    task_tools.update_task_context(task['id'], facts=['value is 1'])
    config.access_mode = 'blender'
    import task_context
    monkeypatch.setattr(task_context, 'file_state', lambda path: pytest.fail('File access outside profile'))
    context = task_tools.get_task_context(task['id'])
    assert context['facts_status'] == 'needs_review'
    assert context['facts_stale_reasons'] == ['file_observation_disabled_by_profile']


def test_evidence_scene_revision_and_budget(workspace):
    task = task_tools.start_task('Scene', 'Verify', kind='blender', requirements=['camera'])
    criterion = task['criteria'][0]['id']
    job = runtime.store().put('job', {'status': 'failed', 'message': 'failed'}, task_id=task['id'])
    with pytest.raises(ToolFailure) as caught:
        task_tools.record_task_check(task['id'], criterion, 'passed', evidence=[{'job_id': job['id']}], notes='ok')
    assert caught.value.code == 'evidence_not_successful'
    runtime.store().put('job', dict(job, status='complete'), job['id'], task['id'])
    task_tools.record_task_check(task['id'], criterion, 'passed', evidence=[{'job_id': job['id']}],
                                 notes='Camera checked', scene_revision='a' * 64)
    runtime.store().put('operation', {'status': 'complete', 'result': {'scene_revision': 'b' * 64}}, task_id=task['id'])
    assert task_tools.get_task_context(task['id'])['criteria'][0]['stale']
    task_tools.update_task_context(task['id'], facts=['x' * 2000] * 30)
    import json
    context = task_tools.get_task_context(task['id'], max_characters=4000)
    assert len(json.dumps(context, ensure_ascii=False)) <= 4000 and context['truncated_fields']


def test_instruction_scopes_overrides_and_truncation(workspace):
    root, _ = workspace
    folder = root / 'src' / 'nested'
    folder.mkdir(parents=True)
    (root / 'AGENTS.md').write_text('Root rules', encoding='utf-8')
    (root / 'src' / 'AGENTS.md').write_text('Ignored', encoding='utf-8')
    (root / 'src' / 'AGENTS.override.md').write_text('Override rules', encoding='utf-8')
    (folder / 'CLAUDE.md').write_text('Leaf rules', encoding='utf-8')
    result = code_agent.get_project_instructions('src/nested/new.py')
    assert [s['content'] for s in result['sources']] == ['Root rules', 'Override rules', 'Leaf rules']
    assert 'instructions' in code_agent.get_project_context('src/nested')
    (root / 'AGENTS.md').write_text('x' * 5000, encoding='utf-8')
    result = code_agent.get_project_instructions('src/nested/new.py', max_characters=1000)
    assert result['truncated'] and len(result['skipped_sources']) == 2


@pytest.mark.parametrize('extension', ['py', 'ts'])
def test_real_cross_file_definition_references_and_diagnostics(workspace, extension):
    root, _ = workspace
    if extension == 'py':
        (root / 'lib.py').write_text('def double(value):\n    return value * 2\n', encoding='utf-8')
        (root / 'main.py').write_text('from lib import double\nresult = double(2)\n', encoding='utf-8')
        column = 12
        bad = 'result = missing_name\n'
    else:
        (root / 'lib.ts').write_text('export function double(value: number) { return value * 2; }\n', encoding='utf-8')
        (root / 'main.ts').write_text("import {double} from './lib';\nconst result = double(2);\n", encoding='utf-8')
        column = 18
        bad = 'const value: number = "wrong";\n'
    definitions = code_agent.inspect_code('main.' + extension, 'definition', line=2, column=column)
    assert any(item['path'].endswith('lib.' + extension) and item.get('name') == 'double' for item in definitions['items'])
    references = code_agent.inspect_code('lib.' + extension, 'references', line=1, column=6 if extension == 'py' else 18)
    assert any(item['path'].endswith('main.' + extension) for item in references['items'])
    assert code_agent.inspect_code('lib.' + extension, 'symbols')['items']
    (root / ('bad.' + extension)).write_text(bad, encoding='utf-8')
    diagnostics = code_agent.inspect_code('bad.' + extension, 'diagnostics')
    assert any(item['severity'] == 'error' for item in diagnostics['items'])


def test_background_failure_details_and_mcp_schema(workspace):
    root, config = workspace
    app = create_mcp_app(config.bearer_token, config=config)
    def partial_failure():
        raise ToolFailure('partial', 'Failed after write', True, changes_partially_applied=True,
                          checkpoint_id='checkpoint', operation_id='op', context={'scene': 'Test'})
    runtime.tool_registry['partial_failure'] = partial_failure
    runtime.tool_groups['partial_failure'] = 'code'
    job = job_manager.start_job('partial_failure', {})
    deadline = time.monotonic() + 5
    while job_manager.get_job_status(job['id'])['status'] in ('queued', 'running'):
        assert time.monotonic() < deadline
        time.sleep(.02)
    with pytest.raises(ToolFailure) as caught:
        job_manager.get_job_result(job['id'])
    assert caught.value.retryable and caught.value.details['changes_partially_applied']
    assert caught.value.details['checkpoint_id'] == 'checkpoint'
    assert caught.value.details['job_id'] == job['id']
    async def check():
        listed = {t.name: t for t in await app.mcp.list_tools()}
        assert listed['inspect_code'].annotations.readOnlyHint
        assert not listed['record_task_check'].annotations.readOnlyHint
        assert 'refresh_scene' in listed['get_task_context'].inputSchema['properties']
        (root / 'sample.py').write_text('answer = 42\n', encoding='utf-8')
        result = await app.mcp.call_tool('inspect_code', {'path': 'sample.py'})
        assert not result.isError and result.structuredContent['data']['items']
        result = await app.mcp.call_tool('get_job_result', {'job_id': job['id']})
        assert result.isError and result.structuredContent['error']['details']['context']['scene'] == 'Test'
    asyncio.run(check())
    assert not {'inspect_code', 'get_project_instructions'} & {f.__name__ for f in get_active_tools('blender')}


def test_job_evidence_cannot_claim_a_newer_file_version(workspace):
    root, config = workspace
    file = root / 'checked.py'
    file.write_text('value = 1\n', encoding='utf-8')
    task = task_tools.start_task('Verify', 'Check code', requirements=['correct value'], tracked_files=['checked.py'])
    create_mcp_app(config.bearer_token, config=config)
    def successful_check():
        return {'checked': True}
    runtime.tool_registry['successful_check'] = successful_check
    runtime.tool_groups['successful_check'] = 'code'
    job = job_manager.start_job('successful_check', {}, task_id=task['id'])
    deadline = time.monotonic() + 5
    while job_manager.get_job_status(job['id'])['status'] in ('queued', 'running'):
        assert time.monotonic() < deadline
        time.sleep(.02)
    assert job_manager.get_job_status(job['id'])['checked_files']
    file.write_text('value = 2\n', encoding='utf-8')
    with pytest.raises(ToolFailure) as caught:
        task_tools.record_task_check(task['id'], task['criteria'][0]['id'], 'passed',
                                     evidence=[{'job_id': job['id']}], notes='Old check')
    assert caught.value.code == 'evidence_inputs_changed'
