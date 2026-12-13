"""Durable background jobs; only registered, enabled tools may be dispatched."""
from __future__ import annotations

import json
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from mcp.server.fastmcp import Image
import runtime
from state_store import ToolFailure

_local = threading.local()
_manager_guard = threading.Lock()
FORBIDDEN_JOB_TOOLS = {"start_job", "get_job_status", "get_job_result", "cancel_job", "list_jobs"}


def cancellation_event():
    return getattr(_local, "cancel", None)


class JobManager:
    def __init__(self, workers: int = 3):
        self.pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="agentbox-job")
        self.pools = {'default': self.pool}
        self.workers = workers
        self.futures, self.events = {}, {}
        self.stores = {}
        self.lock = threading.RLock()
        self.closed = False
        runtime.base_store().interrupt_unfinished_jobs()
        for store in runtime._profile_stores.values():
            store.interrupt_unfinished_jobs()

    def submit(self, tool_name: str, arguments: dict, task_id: str = "", operation_id: str = ""):
        if self.closed:
            raise ToolFailure('server_stopping', 'Сервер завершает работу; новые задания не принимаются', True)
        if tool_name not in runtime.tool_registry or tool_name in FORBIDDEN_JOB_TOOLS:
            raise ToolFailure("tool_not_allowed", "Инструмент недоступен в текущем профиле")
        if runtime.tool_groups[tool_name] not in runtime.config().groups() or tool_name in runtime.config().disabled_tools:
            raise ToolFailure('tool_not_allowed', 'Инструмент недоступен в профиле этого агента')
        from mcp.server.fastmcp.utilities.func_metadata import func_metadata
        try:
            model = func_metadata(runtime.tool_registry[tool_name]).arg_model
            arguments = model.model_validate(arguments).model_dump()
        except Exception as error:
            raise ToolFailure("invalid_arguments", str(error)) from error
        if task_id:
            runtime.store().get("task", task_id)
        with self.lock:
            if self.closed:
                raise ToolFailure("server_stopping", "Сервер завершает работу; новые задания не принимаются", True)
            if operation_id:
                try:
                    pointer = runtime.store().get("job_operation", operation_id)
                    old = runtime.store().get("job", pointer["job_id"])
                except ToolFailure:
                    old = next((r for r in runtime.store().list("job",limit=500) if r.get("operation_id") == operation_id),None)
                if old:
                    if old["tool_name"] != tool_name or old["arguments"] != arguments or old["task_id"] != task_id:
                        raise ToolFailure("operation_conflict", "operation_id принадлежит другому заданию")
                    return dict(old, reused=True)
            record = runtime.store().put("job", {"tool_name": tool_name, "arguments": arguments,
                "status": "queued", "operation_id": operation_id, "cancellation_supported": tool_name == "run_command",
                "message": "Ожидает выполнения", "result": None}, task_id=task_id)
            if operation_id:
                runtime.store().put("job_operation", {"job_id":record["id"]}, operation_id, task_id)
            event = self.events[record["id"]] = threading.Event()
            self.stores[record['id']] = runtime.store()
            from agent_profiles import identity
            profile_id = identity.get()
            if profile_id not in self.pools:
                self.pools[profile_id] = ThreadPoolExecutor(max_workers=self.workers, thread_name_prefix='agentbox-job-' + profile_id)
            future = self.pools[profile_id].submit(runtime.job_context().run, self._work, record, event)
            self.futures[record["id"]] = future
            future.add_done_callback(lambda finished, job_id=record["id"]: self._release(job_id))
            return record

    def _release(self, job_id):
        # Results live in SQLite. Keeping completed Future objects retains potentially
        # large arguments and tracebacks for the lifetime of the server.
        with self.lock:
            self.futures.pop(job_id, None)
            self.events.pop(job_id, None)
            self.stores.pop(job_id, None)

    def _work(self, record: dict, event):
        from tool_bridge import run_sync
        from artifact_tools import register_file
        with self.lock:
            if event.is_set(): return
            record = runtime.store().put("job", dict(record, status="running", message="Выполняется"),
                                          record["id"], record["task_id"])
        _local.cancel = event
        from usage_stats import begin_call, finish_call
        usage = begin_call(record['tool_name'], record['arguments'], background=True)
        if record['task_id'] and runtime.tool_groups[record['tool_name']] == 'code':
            try:
                from task_context import track_files
                task = runtime.store().get('task', record['task_id'])
                record['input_files'] = track_files([f['path'] for f in task.get('tracked_files', [])])
            except (ToolFailure, OSError) as observation_error:
                record['file_observation_error'] = str(observation_error)
        try:
            result = run_sync(runtime.tool_registry[record["tool_name"]], record["arguments"],
                              runtime.tool_groups[record["tool_name"]])
            if isinstance(result, list) and any(isinstance(item, Image) for item in result):
                artifacts, text = [], []
                for item in result:
                    if isinstance(item, Image):
                        content = item.to_image_content()
                        import base64
                        suffix = ".jpg" if content.mimeType == "image/jpeg" else ".png"
                        path = runtime.artifact_directory() / (uuid.uuid4().hex + suffix)
                        path.write_bytes(base64.b64decode(content.data))
                        artifacts.append(register_file(path, "job_result", record["task_id"]))
                    else:
                        text.append(str(item))
                result = {"artifacts": artifacts, "text": text}
            if record.get('input_files'):
                try:
                    record['checked_files'] = track_files([f['path'] for f in record['input_files']])
                    record['files_changed_during_job'] = record['input_files'] != record['checked_files']
                except (ToolFailure, OSError) as observation_error:
                    record['file_observation_error'] = str(observation_error)
            with self.lock:
                runtime.store().put("job", dict(record, status="complete", result=result, message="Готово"),
                                    record["id"], record["task_id"])
            finish_call(usage, result, True)
        except Exception as error:
            finish_call(usage, str(error), False)
            status = "cancelled" if event.is_set() else "failed"
            with self.lock:
                runtime.store().put("job", dict(record, status=status, error=str(error),
                                    error_code=getattr(error, "code", "internal_error"),
                                    error_details=getattr(error, "details", {}),
                                    error_retryable=getattr(error, "retryable", False), message=str(error)[:500]),
                                    record["id"], record["task_id"])
        finally:
            _local.cancel = None

    def cancel(self, job_id):
        with self.lock:
            record = runtime.store().get("job", job_id)
            future = self.futures.get(job_id)
            if record["status"] not in ("queued", "running", "cancelling"):
                return record
            event = self.events.get(job_id)
            if future and future.cancel():
                if event: event.set()
                return runtime.store().put("job", dict(record, status="cancelled", message="Отменено до запуска"), job_id, record["task_id"])
            if not record.get("cancellation_supported"):
                raise ToolFailure("cannot_interrupt", "Blender/браузер выполняет команду. Можно отменить только ожидающее задание; выполняющееся нужно дождаться.")
            if event is None:
                raise ToolFailure("cannot_interrupt", "Задание не принадлежит текущему процессу")
            event.set()
            return runtime.store().put("job", dict(record, status="cancelling", message="Останавливается"), job_id, record["task_id"])

    def close(self):
        with self.lock:
            self.closed = True
            for job_id, event in list(self.events.items()):
                store = self.stores.get(job_id, runtime.store())
                record = store.get("job", job_id)
                future = self.futures.get(job_id)
                if future and future.cancel():
                    event.set()
                    store.put("job", dict(record, status="cancelled", message="Сервер остановлен до запуска"), job_id, record["task_id"])
                elif record.get("cancellation_supported"):
                    event.set()
            for pool in self.pools.values():
                pool.shutdown(wait=False, cancel_futures=True)


def manager() -> JobManager:
    with _manager_guard:
        if runtime.jobs is None:
            runtime.jobs = JobManager(runtime.config().max_jobs)
        return runtime.jobs


def start_job(tool_name: str, arguments: dict, task_id: str = "", operation_id: str = "") -> dict:
    """Start an enabled tool in the background, returning job ID immediately.
    Poll get_job_status, then get_job_result. Preserve operation_id to avoid duplicate jobs.
    Supports long renders, imports, generation and terminal commands; disabled tools stay blocked."""
    return manager().submit(tool_name, arguments, task_id, operation_id)


FINISHED_JOB_STATES = ("complete", "failed", "cancelled", "interrupted")


def _job_record(job_id: str, wait_seconds: float) -> dict:
    """Read a job; with wait_seconds > 0 poll until it finishes or the wait (max 50 s) ends."""
    deadline = time.monotonic() + max(0.0, min(float(wait_seconds or 0), 50.0))
    record = runtime.store().get("job", job_id)
    while record["status"] not in FINISHED_JOB_STATES and time.monotonic() < deadline:
        time.sleep(.25)
        record = runtime.store().get("job", job_id)
    return record


def get_job_status(job_id: str, wait_seconds: float = 0) -> dict:
    """Read durable job status; poll_interval_seconds indicates pacing.
    Returns at once by default; wait_seconds (up to 50) waits for the job to finish first."""
    record = _job_record(job_id, wait_seconds)
    return {key: value for key, value in record.items() if key not in ("arguments", "result")} | {"poll_interval_seconds": 2}


def get_job_result(job_id: str, wait_seconds: float = 0) -> dict:
    """Retrieve a completed job. For image results use returned artifact IDs with view_artifact.
    wait_seconds (up to 50) waits for a running job instead of failing with job_pending."""
    record = _job_record(job_id, wait_seconds)
    if record["status"] not in FINISHED_JOB_STATES:
        raise ToolFailure("job_pending", "Задание ещё выполняется", True, status=record["status"])
    if record["status"] != "complete":
        details = dict(record.get("error_details") or {})
        details.update(job_id=job_id, job_status=record["status"])
        raise ToolFailure(record.get("error_code", "job_" + record["status"]),
                          record.get("error", record["message"]),
                          record.get("error_retryable", False), **details)
    return {"job_id": job_id, "result": record["result"]}


def cancel_job(job_id: str) -> dict:
    """Cancel a queued job or stop a running shell process tree.
    Does not pretend to interrupt arbitrary Python already running inside Blender."""
    return manager().cancel(job_id)


def list_jobs(task_id: str = "", limit: int = 50) -> dict:
    """List resumable job IDs and statuses; does not expose a live terminal session."""
    return {"jobs": runtime.store().list("job", task_id, limit)}


ALL_JOB_TOOLS = [start_job, get_job_status, get_job_result, cancel_job, list_jobs]
