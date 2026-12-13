"""Regressions from a real Blender session report: overhead, edits, response size, task protocol."""
import asyncio
import hashlib
import json
import re
import socket

import pytest

import blender_agent
import blender_tools
import code_agent
import runtime
import task_tools
import tools
from app_config import AppConfig, load_config
from server import create_mcp_app
from state_store import ToolFailure
from task_quality import get_task_review, record_task_review


@pytest.fixture
def workspace(tmp_path):
    config = AppConfig(workspace=str(tmp_path), access_mode='full', bearer_token='isolated-test-token')
    runtime.initialize(config, tmp_path / 'data')
    tools.DEFAULT_WORKSPACE = str(tmp_path)
    return tmp_path, config


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


# --- 3. File edits -------------------------------------------------------------------------

def test_write_file_keeps_given_line_endings_and_apply_edits_matches_across_crlf(workspace):
    root, _ = workspace
    message = tools.write_file('patch_me.py', 'def pose():\n    return 1\n')
    assert (root / 'patch_me.py').read_bytes() == b'def pose():\n    return 1\n'  # no CRLF conversion
    assert 'sha256: ' + sha(root / 'patch_me.py') in message
    # A CRLF file (written by another tool) and an LF target_text: the case that failed before.
    (root / 'crlf.py').write_bytes(b'a = 1\r\nb = 2\r\nc = 3\r\n')
    result = code_agent.apply_edits([{'path': 'crlf.py', 'expected_sha256': sha(root / 'crlf.py'),
                                      'target_text': 'a = 1\nb = 2\n', 'replacement_text': 'a = 10\nb = 20\n'}])
    assert (root / 'crlf.py').read_bytes() == b'a = 10\r\nb = 20\r\nc = 3\r\n'
    assert result['files'][0]['sha256'] == sha(root / 'crlf.py')


def test_apply_edits_names_the_failure_and_returns_current_hash(workspace):
    root, _ = workspace
    file = root / 'clip.py'
    file.write_bytes(b'x = 1\ny = 1\nx = 1\n')
    current = sha(file)
    with pytest.raises(ToolFailure) as missing:
        code_agent.apply_edits([{'path': 'clip.py', 'expected_sha256': current, 'target_text': 'z = 1', 'replacement_text': ''}])
    assert missing.value.code == 'edit_target_not_found' and missing.value.details['current_sha256'] == current
    with pytest.raises(ToolFailure) as repeated:
        code_agent.apply_edits([{'path': 'clip.py', 'expected_sha256': current, 'target_text': 'x = 1', 'replacement_text': 'x = 2'}])
    assert repeated.value.code == 'edit_not_unique' and repeated.value.details['occurrences'] == 2
    assert 'строки 1, 3' in str(repeated.value)
    with pytest.raises(ToolFailure) as changed:
        code_agent.apply_edits([{'path': 'clip.py', 'expected_sha256': 'stale', 'target_text': 'y = 1', 'replacement_text': ''}])
    assert changed.value.code == 'file_changed' and changed.value.details['current_sha256'] == current
    assert sha(file) == current  # nothing written by failed calls


def test_several_edits_of_one_file_in_one_call_and_replace_all(workspace):
    root, _ = workspace
    file = root / 'rig.py'
    file.write_bytes(b'\xef\xbb\xbfA = 1\r\nB = 2\r\nC = 3\r\nC = 3\r\n')
    result = code_agent.apply_edits([
        {'path': 'rig.py', 'expected_sha256': sha(file), 'target_text': 'A = 1', 'replacement_text': 'A = 10'},
        {'path': 'rig.py', 'target_text': 'B = 2', 'replacement_text': 'B = 20'},
        {'path': 'rig.py', 'target_text': 'C = 3', 'replacement_text': 'C = 30', 'replace_all': True},
    ])
    assert file.read_bytes() == b'\xef\xbb\xbfA = 10\r\nB = 20\r\nC = 30\r\nC = 30\r\n'
    assert result['files'][0]['replacements'] == 4
    # An edit that fails later in the list leaves the file untouched.
    before = sha(file)
    with pytest.raises(ToolFailure):
        code_agent.apply_edits([{'path': 'rig.py', 'expected_sha256': before, 'target_text': 'A = 10', 'replacement_text': 'A = 0'},
                                {'path': 'rig.py', 'target_text': 'missing', 'replacement_text': ''}])
    assert sha(file) == before


def test_edit_file_keeps_lf_files_lf_and_overwrite_keeps_crlf(workspace):
    root, _ = workspace
    (root / 'lf.py').write_bytes(b'one\ntwo\n')
    assert 'sha256: ' in tools.edit_file('lf.py', 'two', 'three')
    assert (root / 'lf.py').read_bytes() == b'one\nthree\n'
    (root / 'win.txt').write_bytes(b'old\r\nfile\r\n')
    tools.write_file('win.txt', 'new\ncontent\n')
    assert (root / 'win.txt').read_bytes() == b'new\r\ncontent\r\n'


def test_read_file_reports_hash_and_continues_long_files(workspace):
    root, _ = workspace
    file = root / 'long.py'
    file.write_text(''.join(f'line_{i} = "{"x" * 90}"\n' for i in range(2000)), encoding='utf-8')
    text = tools.read_file('long.py')
    assert 'sha256: ' + sha(file) in text.splitlines()[0]
    assert len(text) < 70000
    following = int(re.search(r'more: start_line=(\d+)', text)[1])
    assert tools.read_file('long.py', start_line=following).splitlines()[1].lstrip().startswith(f'{following} |')


def test_list_directory_is_bounded(workspace):
    root, _ = workspace
    for i in range(50):
        (root / 'Export' / f'clip_{i:02}').mkdir(parents=True)
        for j in range(20):
            (root / 'Export' / f'clip_{i:02}' / f'frame_{j}.png').write_bytes(b'')
    listing = tools.list_directory('.', recursive=True, max_depth=3)
    assert len(listing.splitlines()) <= 302 and 'more entries not shown' in listing


# --- 5. Task protocol --------------------------------------------------------------------------

def test_facts_saved_with_completion_do_not_invalidate_a_passed_review(workspace):
    root, _ = workspace
    (root / 'result.txt').write_text('4', encoding='utf-8')
    task = task_tools.start_task('Review', 'Produce 4', quality_mode='thorough', requirements=['Result is 4', 'Saved'],
                                 tracked_files=['result.txt'])
    saved = task_tools.record_task_checks(task['id'], [
        {'criterion_id': c['id'], 'status': 'passed', 'file_paths': ['result.txt'], 'notes': 'Read the file: 4'}
        for c in task['criteria']])
    assert saved['saved'] == 2 and saved['quality']['next_action'] == 'review'
    packet = get_task_review(task['id'])
    record_task_review(task['id'], packet['review_token'], [
        {'criterion_id': c['id'], 'challenge': 'Is it 3?', 'observation': 'It is 4', 'result': 'passed'}
        for c in packet['criteria']], 'Checked')
    done = task_tools.update_task_context(task['id'], status='complete', facts=['result.txt contains 4'],
                                          completed_steps=['wrote result'])
    assert done['status'] == 'complete'
    # Compact response: no evidence/notes/review history.
    assert 'quality_reviews' not in done and 'notes' not in done['criteria'][0]
    # A real change is still detected, and the reason is named.
    (root / 'result.txt').write_text('5', encoding='utf-8')
    quality = task_tools.get_task_context(task['id'])['quality']
    assert quality['review_stale'] and 'files' in quality['review_stale_reasons']


def test_legacy_review_tokens_stay_valid(workspace):
    root, _ = workspace
    (root / 'result.txt').write_text('4', encoding='utf-8')
    task = task_tools.start_task('Old', 'Produce 4', quality_mode='thorough', requirements=['Result is 4'],
                                 tracked_files=['result.txt'])
    task_tools.record_task_check(task['id'], task['criteria'][0]['id'], 'passed', file_paths=['result.txt'], notes='4')
    from task_quality import review_snapshot
    saved = runtime.store().get('task', task['id'])
    legacy = review_snapshot(saved)['legacy_review_token']
    runtime.store().mutate('task', task['id'], lambda t: dict(t, review_count=1, status='complete', quality_review={
        'status': 'passed', 'review_token': legacy, 'inspections': [], 'summary': 'old',
        'checked_at': '2026-10-07T19:10:40+00:00', 'assessment': 'agent_report'}))
    assert task_tools.get_task_context(task['id'])['status'] == 'complete'


def test_batch_checks_are_all_or_none(workspace):
    root, _ = workspace
    (root / 'a.txt').write_text('a', encoding='utf-8')
    task = task_tools.start_task('Batch', 'Check', requirements=['one', 'two'], tracked_files=['a.txt'])
    first, second = (c['id'] for c in task['criteria'])
    with pytest.raises(ToolFailure) as failure:
        task_tools.record_task_checks(task['id'], [
            {'criterion_id': first, 'status': 'passed', 'file_paths': ['a.txt'], 'notes': 'ok'},
            {'criterion_id': second, 'status': 'passed', 'file_paths': ['a.txt'], 'notes': ''}])
    assert failure.value.code == 'check_notes_required' and failure.value.details['check'] == 2
    assert all(c['status'] == 'unverified' for c in task_tools.get_task_context(task['id'])['criteria'])


def test_list_tasks_returns_short_summaries(workspace):
    task = task_tools.start_task('Summary', 'x' * 5000, requirements=['r' * 500] * 1)
    listed = task_tools.list_tasks()['tasks'][0]
    assert listed['task_id'] == task['id'] and 'brief' not in listed and 'criteria_summary' in listed


# --- 1, 2, 4, 6, 7, 9. Blender ------------------------------------------------------------------

def fake_blender(outcome, captured=None):
    def run(code, timeout=None):
        if captured is not None:
            captured.append(code)
        marker = re.search(r"__AGENTBOX_OPERATION_[0-9a-f]+__", code)[0]
        return 'printed by agent\n' + marker + json.dumps(outcome)
    return run


def test_execute_is_one_round_trip_without_checkpoint_or_context_by_default(workspace, monkeypatch):
    calls = []
    monkeypatch.setattr(blender_agent, 'run_script', fake_blender(
        {'scene_revision_before': 'a' * 64, 'scene_revision': 'b' * 64, 'created_objects': [], 'seconds': 0.01}, calls))
    result = blender_agent.execute_blender_code('import bpy')
    assert len(calls) == 1
    params = json.loads(eval(re.search(r'json\.loads\((.*)\)\n', calls[0])[1]))
    assert params['checkpoint_path'] == '' and not params['inspect_after']
    assert result['scene_revision'] == 'b' * 64 and result['scene_changed'] and result['checkpoint_id'] == ''
    assert 'context' not in result and result['output'] == 'printed by agent\n'
    assert not list((runtime.store().directory / 'checkpoints').glob('*.blend'))


def test_error_puts_the_traceback_first_and_omits_scene_context(workspace, monkeypatch):
    traceback_text = 'Traceback (most recent call last):\n  File "<agentbox-operation>", line 3, in <module>\nNameError: name \'arm\' is not defined\n'
    monkeypatch.setattr(blender_agent, 'run_script', fake_blender({
        'error': traceback_text, 'error_phase': 'user_code', 'scene_revision_before': 'a' * 64,
        'scene_revision': 'b' * 64, 'created_objects': ['Cube']}))
    with pytest.raises(ToolFailure) as caught:
        blender_agent.execute_blender_code('import bpy\n\narm.pose', operation_id='err-1')
    assert str(caught.value).startswith('Traceback') and 'line 3' in str(caught.value)
    details = caught.value.details
    assert 'context' not in details and details['changes_partially_applied'] is True
    assert details['created_objects'] == ['Cube'] and details['output'] == 'printed by agent\n'
    from tool_bridge import failure_result
    payload = failure_result(caught.value, 'r').content[0].text
    assert len(payload) < 3000 and payload.index('Traceback') < payload.index('details')


def test_not_running_blender_is_reported_as_not_started_and_can_be_retried(workspace, monkeypatch):
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        free_port = probe.getsockname()[1]
    monkeypatch.setattr(blender_tools._client, 'port', free_port)
    with pytest.raises(ToolFailure) as caught:
        blender_agent.execute_blender_code('import bpy', operation_id='op-offline')
    assert caught.value.code == 'blender_not_running'
    assert caught.value.details['operation_may_still_be_running'] is False
    assert caught.value.details['changes_may_have_been_applied'] is False
    assert 'launch_blender' in str(caught.value)
    assert blender_agent.get_operation_status('op-offline')['status'] == 'not_started'
    monkeypatch.setattr(blender_agent, 'run_script', fake_blender(
        {'scene_revision_before': 'a' * 64, 'scene_revision': 'a' * 64, 'created_objects': []}))
    assert blender_agent.execute_blender_code('import bpy', operation_id='op-offline')['reused'] is False


def test_explicit_checkpoint_and_images_in_the_same_response(workspace, monkeypatch, tmp_path):
    from PIL import Image
    render = tmp_path / 'render.png'
    Image.new('RGB', (64, 32), 'red').save(render)

    def run(code, timeout=None):
        params = json.loads(eval(re.search(r'json\.loads\((.*)\)\n', code)[1]))
        open(params['checkpoint_path'], 'wb').write(b'BLENDER-copy')
        marker = re.search(r"__AGENTBOX_OPERATION_[0-9a-f]+__", code)[0]
        return marker + json.dumps({'scene_revision_before': 'a' * 64, 'scene_revision': 'b' * 64, 'created_objects': [],
                                    'checkpoint_saved': True, 'images': [{'path': str(render), 'label': 'pose'}]})
    monkeypatch.setattr(blender_agent, 'run_script', run)
    result = blender_agent.execute_blender_code('ab_show("render.png")', checkpoint=True, show_images=[str(render)])
    assert isinstance(result, list) and any(hasattr(item, 'to_image_content') for item in result)
    data = json.loads(result[0])
    assert data['checkpoint_id'] and len(data['images']) == 1 and data['images'][0]['artifact_id']
    assert blender_agent.list_checkpoints()['checkpoints'][0]['id'] == data['checkpoint_id']


def test_run_blender_script_sends_file_source_args_and_identity(workspace, monkeypatch):
    root, _ = workspace
    (root / 'pose_tool.py').write_bytes(b'print(ARGS)\n')
    calls = []
    monkeypatch.setattr(blender_agent, 'run_script', fake_blender(
        {'scene_revision_before': 'a' * 64, 'scene_revision': 'a' * 64, 'created_objects': []}, calls))
    blender_agent.run_blender_script('pose_tool.py', args=['Walk', 12], namespace='robot', read_only=True)
    params = json.loads(eval(re.search(r'json\.loads\((.*)\)\n', calls[0])[1]))
    assert params['script'] and params['filename'] == str(root / 'pose_tool.py')
    assert params['source'] == 'print(ARGS)\n' and params['args'] == ['Walk', 12] and params['namespace'] == 'robot'
    with pytest.raises(ToolFailure):
        blender_agent.run_blender_script('missing.py')


def test_auto_checkpoints_are_off_after_migration_and_pruned_when_enabled(tmp_path):
    path = tmp_path / 'config.json'
    path.write_text(json.dumps({'version': 2, 'auto_checkpoint': True, 'workspace': str(tmp_path)}), encoding='utf-8')
    assert load_config(path).auto_checkpoint is False
    path.write_text(json.dumps({'version': 3, 'auto_checkpoint': True, 'workspace': str(tmp_path)}), encoding='utf-8')
    assert load_config(path).auto_checkpoint is True


# --- 8. Project tool profile -------------------------------------------------------------------

def test_project_profile_hides_tools_from_list_and_calls(workspace):
    root, config = workspace
    (root / '.agentbox.json').write_text(json.dumps({'enabled_groups': ['tasks', 'artifacts', 'code', 'blender'],
                                                    'disabled_tools': ['focus_object']}), encoding='utf-8')

    async def run():
        app = create_mcp_app(config.bearer_token, config=config)
        handler = app.mcp._mcp_server.request_handlers
        from mcp import types
        listed = (await handler[types.ListToolsRequest](types.ListToolsRequest(method='tools/list'))).root.tools
        names = {tool.name for tool in listed}
        assert 'execute_blender_code' in names and 'run_blender_script' in names and 'launch_blender' in names
        assert not names & {'focus_object', 'desktop_click', 'search_sketchfab_models', 'browser_navigate'}
        assert 'get_polyhaven_status' not in names  # merged into get_blender_status
        denied = await app.mcp.call_tool('desktop_click', {'x': 1, 'y': 1})
        assert denied.isError and denied.structuredContent['error']['code'] == 'disabled_by_project'
        info = await app.mcp.call_tool('get_agent_instructions', {})
        assert info.structuredContent['data']['project_tool_profile']['active']
        return len(names)
    count = asyncio.run(run())
    assert count < 60
