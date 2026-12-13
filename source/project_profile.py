"""Project tool profile: .agentbox.json in an agent's workspace narrows its tool list.

{"enabled_groups": ["tasks", "artifacts", "code", "blender", "browser"],
 "disabled_tools": ["focus_object"]}

The file can only hide tools that the agent's access profile already grants. It is read
on every tools/list and tool call (cached by modification time), so it applies without
restarting the server; clients that cache the list see it on reconnect.
"""
from __future__ import annotations

import json
import threading
from pathlib import Path

from app_config import GROUPS

FILE_NAME = ".agentbox.json"
_cache: dict = {}
_guard = threading.Lock()


def load(workspace: str) -> dict:
    """{'enabled_groups': set | None, 'disabled_tools': set, 'path': str, 'error': str}."""
    path = Path(workspace or ".") / FILE_NAME
    try:
        stat = path.stat()
    except OSError:
        return {"enabled_groups": None, "disabled_tools": set(), "path": "", "error": ""}
    key = (stat.st_mtime_ns, stat.st_size)
    with _guard:
        cached = _cache.get(str(path))
        if cached and cached[0] == key:
            return cached[1]
    result = {"enabled_groups": None, "disabled_tools": set(), "path": str(path), "error": ""}
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
        if not isinstance(raw, dict):
            raise ValueError("ожидается JSON-объект")
        groups = raw.get("enabled_groups")
        if groups is not None:
            if not isinstance(groups, list) or set(groups) - set(GROUPS):
                raise ValueError("enabled_groups: список из " + ", ".join(GROUPS))
            result["enabled_groups"] = set(groups)
        disabled = raw.get("disabled_tools", [])
        if not isinstance(disabled, list) or not all(isinstance(name, str) for name in disabled):
            raise ValueError("disabled_tools: список имён инструментов")
        result["disabled_tools"] = set(disabled)
    except (OSError, ValueError) as error:
        # A broken file must not silently hide tools; report it in get_agent_instructions.
        result = {"enabled_groups": None, "disabled_tools": set(), "path": str(path), "error": str(error)}
    with _guard:
        _cache[str(path)] = (key, result)
    return result


def allows(name: str, group: str | None, workspace: str) -> bool:
    profile = load(workspace)
    if name in profile["disabled_tools"]:
        return False
    return profile["enabled_groups"] is None or group in profile["enabled_groups"]


def describe(workspace: str) -> dict:
    profile = load(workspace)
    return {"file": profile["path"] or str(Path(workspace or ".") / FILE_NAME), "active": bool(profile["path"]) and not profile["error"],
            "enabled_groups": sorted(profile["enabled_groups"]) if profile["enabled_groups"] is not None else "all",
            "disabled_tools": sorted(profile["disabled_tools"]), "error": profile["error"]}
