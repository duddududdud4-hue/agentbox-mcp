"""Deterministic job lifecycle regressions, including histories larger than 500."""
import threading
from concurrent.futures import Future
import pytest
import runtime
from app_config import AppConfig
from job_manager import JobManager
from state_store import ToolFailure


@pytest.fixture
def manager(tmp_path):
    runtime.initialize(AppConfig(workspace=str(tmp_path), access_mode='full'), tmp_path / 'data')
    manager = JobManager(1)
    yield manager
    manager.close(); manager.pool.shutdown(wait=True)


def test_completed_job_releases_handles_but_retains_result(manager):
    def example(): return {'answer': 42}
    runtime.tool_registry['example'] = example; runtime.tool_groups['example'] = 'code'
    # Wait for the callback as well as the Future result.
    released = threading.Event(); original = manager._release
    def release(job_id): original(job_id); released.set()
    manager._release = release
    job = manager.submit('example', {}, operation_id='remember')
    assert released.wait(5)
    assert job['id'] not in manager.futures and job['id'] not in manager.events
    saved = runtime.store().get('job', job['id'])
    assert saved['status'] == 'complete' and saved['result'] == {'answer': 42}
    assert manager.submit('example', {}, operation_id='remember')['id'] == job['id']


def test_cancel_queued_job_survives_synchronous_cleanup_callback(manager):
    record = runtime.store().put('job', {'status': 'queued', 'message': 'queued', 'cancellation_supported': False})
    job_id = record['id']; future = Future()
    manager.futures[job_id] = future; manager.events[job_id] = threading.Event()
    future.add_done_callback(lambda _: manager._release(job_id))
    assert manager.cancel(job_id)['status'] == 'cancelled'
    assert job_id not in manager.events and job_id not in manager.futures


def test_shutdown_records_cancelled_queue_and_rejects_submissions(manager):
    record = runtime.store().put('job', {'status': 'queued', 'message': 'queued'})
    job_id = record['id']; manager.events[job_id] = threading.Event(); manager.futures[job_id] = Future()
    manager.futures[job_id].add_done_callback(lambda _: manager._release(job_id))
    manager.close()
    assert runtime.store().get('job', job_id)['status'] == 'cancelled'
    def example(): return {}
    runtime.tool_registry['example'] = example
    with pytest.raises(ToolFailure) as error: manager.submit('example', {})
    assert error.value.code == 'server_stopping'


def test_restart_recovers_jobs_outside_recent_history(manager):
    old = runtime.store().put('job', {'status': 'running', 'message': 'old'})
    for i in range(505): runtime.store().put('job', {'status': 'complete', 'result': i})
    newer = runtime.store().list('job', limit=500)
    assert old['id'] not in {r['id'] for r in newer}
    runtime.store().interrupt_unfinished_jobs()
    assert runtime.store().get('job', old['id'])['status'] == 'interrupted'
    assert runtime.store().get('job', newer[0]['id'])['status'] == 'complete'


def test_concurrent_first_requests_share_one_manager(monkeypatch):
    import time
    import job_manager
    from concurrent.futures import ThreadPoolExecutor
    created=[]
    def factory(workers):
        time.sleep(.02)
        instance=object(); created.append(instance); return instance
    monkeypatch.setattr(runtime, 'jobs', None)
    monkeypatch.setattr(job_manager, 'JobManager', factory)
    with ThreadPoolExecutor(max_workers=8) as pool:
        managers=list(pool.map(lambda _:job_manager.manager(), range(8)))
    assert len(created)==1 and all(item is created[0] for item in managers)
