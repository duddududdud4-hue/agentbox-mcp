"""Additive MCP usability fixes: waiting for jobs, free file paths, rendering a covered window."""
import os
import threading
import time
from pathlib import Path

import pytest

import runtime
import job_manager
import tools
from app_config import AppConfig
from state_store import StateStore, ToolFailure


@pytest.fixture()
def store(tmp_path, monkeypatch):
    monkeypatch.setenv('AGENTBOX_DATA_DIR', str(tmp_path / 'data'))
    data = StateStore(tmp_path / 'data')
    monkeypatch.setattr(runtime, 'store', lambda: data)
    return data


def make_job(store, status):
    return store.put('job', {'status': status, 'message': status, 'task_id': '', 'arguments': {}, 'result': {'output': 'done'}}, None, '')['id']


def test_get_job_result_without_wait_still_reports_pending(store):
    job = make_job(store, 'running')
    with pytest.raises(ToolFailure) as error:
        job_manager.get_job_result(job)
    assert error.value.code == 'job_pending'


def test_get_job_result_waits_for_a_job_that_finishes(store):
    job = make_job(store, 'running')

    def finish():
        time.sleep(.6)
        record = store.get('job', job)
        store.put('job', dict(record, status='complete', message='done'), job, '')
    threading.Thread(target=finish).start()
    began = time.monotonic()
    result = job_manager.get_job_result(job, wait_seconds=10)
    assert result['result']['output'] == 'done'
    assert .5 < time.monotonic() - began < 5


def test_get_job_status_wait_returns_when_the_wait_ends(store):
    job = make_job(store, 'running')
    began = time.monotonic()
    status = job_manager.get_job_status(job, wait_seconds=.6)
    assert status['status'] == 'running' and .5 < time.monotonic() - began < 3
    assert 'result' not in status and status['poll_interval_seconds'] == 2


def test_a_finished_job_is_returned_at_once(store):
    job = make_job(store, 'complete')
    began = time.monotonic()
    assert job_manager.get_job_result(job, wait_seconds=30)['job_id'] == job
    assert time.monotonic() - began < 1


def test_agents_open_any_absolute_path_and_relative_paths_start_in_workspace(store, tmp_path, monkeypatch):
    workspace = tmp_path / 'ws'
    workspace.mkdir()
    elsewhere = tmp_path / 'other-project' / 'scripts' / 'npc.py'
    elsewhere.parent.mkdir(parents=True)
    elsewhere.write_text('class Npc:\n    pass\n', encoding='utf-8')
    config = AppConfig(workspace=str(workspace))
    config.agent_profiles = [{'id': 'p2'}]
    monkeypatch.setattr(runtime, 'base_config', lambda: config)
    monkeypatch.setattr(runtime, 'config', lambda: config)
    assert tools.resolve_path('notes.txt') == (workspace / 'notes.txt').resolve()
    assert tools.resolve_path(str(elsewhere)) == elsewhere.resolve()
    assert 'class Npc' in tools.read_file(str(elsewhere))
    assert tools.write_file(str(tmp_path / 'other-project' / 'new.txt'), 'ok').startswith('Successfully')


def test_browser_opens_local_files_by_path_or_file_url(store, tmp_path, monkeypatch):
    import browser_tools
    page = tmp_path / 'game' / 'export report.html'
    page.parent.mkdir()
    page.write_text('<h1>ok</h1>', encoding='utf-8')
    config = AppConfig(workspace=str(tmp_path / 'ws'))
    monkeypatch.setattr(runtime, 'config', lambda: config)
    opened = []
    class Worker:
        def call(self, action, **arguments):
            opened.append(arguments['url'])
            return {'session_id': 'test'}
    monkeypatch.setattr(browser_tools, 'worker', Worker)
    browser_tools.browser_navigate(str(page))
    browser_tools.browser_navigate(page.as_uri())
    browser_tools.browser_navigate('https://example.com/')
    assert opened == [page.resolve().as_uri(), page.resolve().as_uri(), 'https://example.com/']
    with pytest.raises(ToolFailure) as error:
        browser_tools.browser_navigate(str(tmp_path / 'missing.html'))
    assert error.value.code == 'invalid_browser_url'


@pytest.mark.skipif(os.name != 'nt', reason='Windows only')
def test_print_window_renders_a_real_window_and_rejects_bad_sizes():
    import desktop_tools
    assert desktop_tools._print_window(0, 0, 0) is None
    windows = [w for w in desktop_tools.list_windows()['windows'] if w['bounds'][2] - w['bounds'][0] > 100 and w['bounds'][0] > -1000]
    if not windows:
        pytest.skip('no visible window to render')
    rendered = []
    for window in windows[:6]:
        left, top, right, bottom = window['bounds']
        image = desktop_tools._print_window(window['window_id'], right - left, bottom - top)
        if image is not None:
            assert image.size == (right - left, bottom - top)
            rendered.append(window['title'])
    assert rendered, 'PrintWindow rendered none of the visible windows'
