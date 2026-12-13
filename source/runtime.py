"""Process-local runtime shared by MCP tools; portable persisted state."""
from __future__ import annotations

import threading
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from copy import deepcopy
from dataclasses import replace
from agent_profiles import identity, effective_config
from pathlib import Path
from app_config import AppConfig, data_directory, load_config
from state_store import StateStore

_config: AppConfig | None = None
_store: StateStore | None = None
blender_lock = threading.RLock()
operation_lock = threading.RLock()
tool_registry: dict = {}
tool_groups: dict[str, str] = {}
jobs = None
public_url = ""
_profile_stores = {}
_endpoint_locks = {}
_guard = threading.RLock()
_call_config = ContextVar('agentbox_call_config', default=None)


def initialize(config: AppConfig | None = None, directory: Path | None = None):
    global _config, _store, jobs, public_url
    target = Path(directory or data_directory()).resolve()
    if _store is not None and _store.directory.resolve() != target and jobs is not None:
        jobs.close()
        jobs = None
    _config = config or load_config()
    _store = StateStore(target)
    _profile_stores.clear()
    for profile in _config.agent_profiles:
        if profile.get('enabled', True):
            directory = target / 'profiles' / profile['id']
            _profile_stores[profile['id']] = StateStore(directory)
            for name in ('artifacts', 'checkpoints', 'logs'):
                (directory / name).mkdir(exist_ok=True)
    public_url = ""
    for name in ("artifacts", "checkpoints", "logs"):
        (_store.directory / name).mkdir(exist_ok=True)
    return effective_config(_config, identity.get())


def config() -> AppConfig:
    pinned = _call_config.get()
    if pinned is not None:
        return pinned
    if _config is None:
        initialize()
    return effective_config(_config, identity.get())


@contextmanager
def configuration_snapshot():
    """A tool and its child jobs keep the workspace they started with."""
    token = _call_config.set(deepcopy(config()))
    try:
        yield
    finally:
        _call_config.reset(token)


def job_context():
    context = copy_context()
    context.run(_call_config.set, deepcopy(config()))
    return context


def apply_workspaces(workspaces: dict) -> dict:
    """Replace only live workspace paths; preserve stores, jobs and transport."""
    global _config
    with _guard:
        current = base_config()
        allowed = {'default', *(p['id'] for p in current.agent_profiles)}
        if not isinstance(workspaces, dict) or not workspaces or set(workspaces) - allowed:
            raise ValueError('Некорректные профили рабочих папок')
        if any(not isinstance(value, str) or not value.strip() for value in workspaces.values()):
            raise ValueError('Укажите рабочую папку')
        paths = {key: str(Path(value).expanduser().resolve()) for key, value in workspaces.items()}
        updated = replace(current, workspace=paths.get('default', current.workspace),
            agent_profiles=[dict(p, workspace=paths.get(p['id'], p['workspace'])) for p in current.agent_profiles])
        # Validate against the running profiles, even if saved access settings differ.
        replace(updated, setup_complete=False).validate()
        for path in paths.values():
            Path(path).mkdir(parents=True, exist_ok=True)
        updated.validate()
        _config = updated
        return {'default': updated.workspace, **{p['id']: p['workspace'] for p in updated.agent_profiles}}


def store() -> StateStore:
    if _store is None:
        initialize()
    return _store if identity.get() == 'default' else _profile_stores[identity.get()]


def base_config():
    return _config or config()


def base_store():
    return _store or store()


def endpoint_lock():
    cfg = config()
    with _guard:
        return _endpoint_locks.setdefault((cfg.blender_host, cfg.blender_port), threading.RLock())


def artifact_directory() -> Path:
    return store().directory / "artifacts"
