"""Critical review gates, bounded repair cycles and evidence freshness over MCP."""
import asyncio
import json

import pytest

import runtime
import task_tools
import tools
from app_config import AppConfig
from server import create_mcp_app, get_active_tools
from state_store import ToolFailure, StateStore
from task_quality import get_task_review, record_task_review


@pytest.fixture
def workspace(tmp_path):
    config = AppConfig(workspace=str(tmp_path), access_mode='full', bearer_token='isolated-test-token')
    runtime.initialize(config, tmp_path / 'data')
    tools.DEFAULT_WORKSPACE = str(tmp_path)
    (tmp_path / 'result.txt').write_text('Result: 4', encoding='utf-8')
    return tmp_path, config


def make_task(requirements=None, **kwargs):
    return task_tools.start_task('Review', 'Produce the correct result', quality_mode='thorough',
                                 requirements=requirements or ['Result is 4'],
                                 tracked_files=['result.txt'], **kwargs)


def verify(task):
    for criterion in task['criteria']:
        task_tools.record_task_check(task['id'], criterion['id'], 'passed',
                                     file_paths=['result.txt'], notes='Read actual result: 4')


def inspect(packet, result='passed'):
    return [{'criterion_id': c['id'], 'challenge': 'Check that the saved result is not 3 or 5',
             'observation': 'Read the saved file; result is 4' if result == 'passed' else 'The result is wrong',
             'result': result} for c in packet['criteria']]


def review(task, result='passed'):
    packet = get_task_review(task['id'])
    return record_task_review(task['id'], packet['review_token'], inspect(packet, result),
                              'Checked the saved result', expected_revision=packet['revision'])


def test_thorough_requires_separate_review_and_complete_reopens_after_changes(workspace):
    root, _ = workspace
    task = make_task()
    assert task['quality']['next_action'] == 'verify'
    verify(task)
    assert task_tools.get_task_context(task['id'])['quality']['next_action'] == 'review'
    with pytest.raises(ToolFailure) as failure:
        task_tools.update_task_context(task['id'], status='complete')
    assert failure.value.code == 'quality_review_required'
    result = review(task)
    assert result['completion_ready'] and result['quality']['review_count'] == 1
    task_tools.update_task_context(task['id'], status='complete')
    (root / 'result.txt').write_text('Result: 5', encoding='utf-8')
    context = task_tools.get_task_context(task['id'])
    assert not context['completion_ready'] and context['quality']['review_stale']
    assert context['status'] == 'active' and context['saved_status'] == 'complete'
    listed = next(t for t in task_tools.list_tasks()['tasks'] if t['id'] == task['id'])
    assert listed['status'] == 'active' and not listed['completion_ready']


def test_token_rejects_changes_between_observation_and_review(workspace):
    root, _ = workspace
    task = make_task()
    verify(task)
    packet = get_task_review(task['id'])
    (root / 'result.txt').write_text('Changed while reviewing', encoding='utf-8')
    with pytest.raises(ToolFailure) as failure:
        record_task_review(task['id'], packet['review_token'], inspect(packet), 'Old observation')
    assert failure.value.code == 'review_inputs_changed'
    assert runtime.store().get('task', task['id'])['review_count'] == 0


def test_review_covers_every_criterion_and_requires_concrete_fields(workspace):
    task = make_task(['Result is 4', 'Result file is readable'])
    verify(task)
    packet = get_task_review(task['id'])
    for entries, code in ((inspect(packet)[:1], 'review_coverage_required'),
                          ([inspect(packet)[0]] * 2, 'review_coverage_required'),
                          ([dict(i, observation='') for i in inspect(packet)], 'invalid_review')):
        with pytest.raises(ToolFailure) as failure:
            record_task_review(task['id'], packet['review_token'], entries, 'Check')
        assert failure.value.code == code
    assert runtime.store().get('task', task['id'])['review_count'] == 0


def test_failed_review_demotes_pass_and_repair_needs_fresh_review(workspace):
    root, _ = workspace
    task = make_task()
    verify(task)
    result = review(task, 'failed')
    assert result['quality']['next_action'] == 'repair' and not result['completion_ready']
    context = task_tools.get_task_context(task['id'])
    assert context['criteria'][0]['status'] == 'failed'
    (root / 'result.txt').write_text('Repaired result: 4', encoding='utf-8')
    verify(task)
    assert get_task_review(task['id'])['quality']['next_action'] == 'review'
    result = review(task)
    assert result['completion_ready'] and result['quality']['review_count'] == 2
    assert len(runtime.store().get('task', task['id'])['quality_reviews']) == 2


def test_three_failed_reviews_stop_without_allowing_complete_or_reset(workspace):
    task = make_task()
    for cycle in range(3):
        verify(task)
        result = review(task, 'failed')
        assert result['quality']['review_count'] == cycle + 1
    assert result['quality']['next_action'] == 'stop' and result['quality']['budget_exhausted']
    verify(task)
    packet = get_task_review(task['id'])
    with pytest.raises(ToolFailure) as failure:
        record_task_review(task['id'], packet['review_token'], inspect(packet), 'Fourth attempt')
    assert failure.value.code == 'review_budget_exhausted'
    with pytest.raises(ToolFailure):
        task_tools.update_task_context(task['id'], status='complete')
    saved = task_tools.update_task_context(task['id'], status='waiting', next_step='Needs another approach')
    assert saved['status'] == 'waiting' and saved['quality']['review_count'] == 3
    with pytest.raises(ToolFailure):
        task_tools.update_task_context(task['id'], requirements=[])


def test_third_review_can_pass_but_fourth_review_cannot_be_added(workspace):
    task = make_task()
    for _ in range(2):
        verify(task)
        review(task, 'failed')
    verify(task)
    assert review(task)['completion_ready']
    assert task_tools.update_task_context(task['id'], status='complete')['status'] == 'complete'
    packet = get_task_review(task['id'])
    with pytest.raises(ToolFailure) as failure:
        record_task_review(task['id'], packet['review_token'], inspect(packet), 'Different fourth review')
    assert failure.value.code == 'review_budget_exhausted'


def test_retries_are_idempotent_and_context_updates_are_concurrent_safe(workspace):
    task = make_task()
    verify(task)
    packet = get_task_review(task['id'])
    task_tools.update_task_context(task['id'], next_step='Review actual result')
    with pytest.raises(ToolFailure) as failure:
        record_task_review(task['id'], packet['review_token'], inspect(packet), 'Check', packet['revision'])
    assert failure.value.code == 'context_changed'
    first = record_task_review(task['id'], packet['review_token'], inspect(packet), 'Check')
    second = record_task_review(task['id'], packet['review_token'], inspect(packet), 'Check')
    assert first['revision'] == second['revision'] and second['quality']['review_count'] == 1


def test_untracked_by_criterion_but_tracked_by_task_file_invalidates_review(workspace):
    root, _ = workspace
    (root / 'dependency.txt').write_text('Dependency 1', encoding='utf-8')
    task = make_task()
    task_tools.update_task_context(task['id'], tracked_files=['result.txt', 'dependency.txt'])
    verify(task)
    assert review(task)['completion_ready']
    (root / 'dependency.txt').write_text('Dependency 2', encoding='utf-8')
    context = task_tools.get_task_context(task['id'])
    assert context['criteria'][0]['status'] == 'passed'
    assert not context['completion_ready'] and context['quality']['review_stale']
    with pytest.raises(ToolFailure):
        task_tools.update_task_context(task['id'], status='complete')


def test_reference_and_constraint_changes_invalidate_review(workspace):
    root, _ = workspace
    reference_path = runtime.artifact_directory() / 'reference.txt'
    reference_path.write_text('Original reference', encoding='utf-8')
    reference = runtime.store().put('artifact', {'path': str(reference_path), 'mime_type': 'text/plain'})
    task = make_task(reference_ids=[reference['id']])
    verify(task)
    assert review(task)['completion_ready']
    reference_path.write_text('Changed reference', encoding='utf-8')
    assert task_tools.get_task_context(task['id'])['quality']['review_stale']
    reference_path.write_text('Original reference', encoding='utf-8')
    assert task_tools.get_task_context(task['id'])['completion_ready']
    task_tools.update_task_context(task['id'], constraints=['Keep the format unchanged'])
    context = task_tools.get_task_context(task['id'])
    assert context['quality']['review_stale'] and not context['completion_ready']


def test_pending_jobs_are_not_hidden_by_context_history_limit(workspace):
    task = make_task()
    verify(task)
    running = runtime.store().put('job', {'status': 'running'}, task_id=task['id'])
    for _ in range(6):
        runtime.store().put('job', {'status': 'complete'}, task_id=task['id'])
    packet = get_task_review(task['id'])
    assert packet['quality']['next_action'] == 'wait_for_jobs'
    assert packet['quality']['pending_job_ids'] == [running['id']]
    with pytest.raises(ToolFailure) as failure:
        record_task_review(task['id'], packet['review_token'], inspect(packet), 'Cannot finish')
    assert failure.value.code == 'review_not_ready'


def test_blender_boundaries_observe_live_scene_and_detect_late_edits(workspace, monkeypatch):
    import blender_agent
    scene = {'value': 'a' * 64}
    monkeypatch.setattr(blender_agent, 'get_blender_context', lambda **kwargs: {'scene_revision': scene['value']})
    task = make_task(kind='blender')
    task_tools.record_task_check(task['id'], task['criteria'][0]['id'], 'passed',
                                 notes='Read render and scene', file_paths=['result.txt'], scene_revision=scene['value'])
    packet = get_task_review(task['id'])
    assert packet['quality']['scene_observation'] == 'live'
    assert review(task)['completion_ready']
    scene['value'] = 'b' * 64
    with pytest.raises(ToolFailure) as failure:
        task_tools.update_task_context(task['id'], status='complete')
    assert failure.value.code == 'quality_review_required'
    assert get_task_review(task['id'])['quality']['next_action'] == 'verify'
    monkeypatch.setattr(blender_agent, 'get_blender_context', lambda **kwargs: (_ for _ in ()).throw(ToolFailure('offline', 'Offline')))
    context = task_tools.get_task_context(task['id'], refresh_scene=True)
    assert not context['completion_ready'] and not context['quality']['completion_ready']
    assert context['quality']['next_action'] == 'refresh_sources'
    with pytest.raises(ToolFailure):
        task_tools.update_task_context(task['id'], status='complete')


def test_review_persists_across_restart_and_summary_keeps_next_action(workspace):
    _, config = workspace
    task = make_task()
    verify(task)
    assert review(task)['completion_ready']
    directory = runtime.store().directory
    runtime.initialize(config, directory)
    assert StateStore(directory).get('task', task['id'])['review_count'] == 1
    context = task_tools.get_task_context(task['id'], max_characters=4000)
    assert context['quality']['next_action'] == 'complete' and context['completion_ready']
    assert 'quality_reviews' not in context and 'inspections' not in context['quality_review']
    assert len(json.dumps(context, ensure_ascii=False)) <= 4000


def test_modes_preserve_legacy_behavior_and_profile_tool_boundaries(workspace):
    with pytest.raises(ToolFailure):
        task_tools.start_task('No criteria', 'Brief', quality_mode='thorough')
    legacy = task_tools.start_task('Legacy', 'Brief')
    assert task_tools.update_task_context(legacy['id'], status='complete')['status'] == 'complete'
    for mode in ('blender', 'code', 'full'):
        assert {'get_task_review', 'record_task_review'} <= {fn.__name__ for fn in get_active_tools(mode)}


def test_real_mcp_schema_and_error_contract(workspace):
    _, config = workspace

    async def run():
        app = create_mcp_app(config.bearer_token, config=config)
        definitions = {t.name: t for t in await app.mcp.list_tools()}
        assert 'quality_mode' in definitions['start_task'].inputSchema['properties']
        assert definitions['get_task_review'].annotations.readOnlyHint
        assert not definitions['record_task_review'].annotations.readOnlyHint
        async def call(name, args):
            result = await app.mcp.call_tool(name, args)
            assert not result.isError, result
            return result.structuredContent['data']
        task = await call('start_task', {'title': 'MCP', 'brief': 'Verify result', 'quality_mode': 'thorough',
                                        'requirements': ['Result is 4'], 'tracked_files': ['result.txt']})
        verify(task)
        rejected = await app.mcp.call_tool('update_task_context', {'task_id': task['id'], 'status': 'complete'})
        assert rejected.isError and rejected.structuredContent['error']['code'] == 'quality_review_required'
        packet = await call('get_task_review', {'task_id': task['id']})
        saved = await call('record_task_review', {'task_id': task['id'], 'review_token': packet['review_token'],
                                                 'inspections': inspect(packet), 'summary': 'Checked actual result'})
        assert saved['completion_ready']
    asyncio.run(run())
