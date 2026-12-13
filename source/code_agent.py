"""Project context, bounded reading/search, atomic edits, Git and terminal execution."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
import platform
import shutil
import subprocess
import tempfile
import time
import uuid
from pathlib import Path
from typing import Literal
import psutil
import runtime
import tools
from state_store import ToolFailure


def get_project_context(path: str = ".", max_files: int = 150) -> dict:
    """Get workspace, tree, project manifests, agent instructions and Git state.
    Call before editing code. File contents are bounded; use read_files/search_code for detail."""
    root = tools.resolve_path(path)
    if not root.is_dir():
        raise ToolFailure("directory_not_found", "Папка проекта не найдена")
    files = []
    for directory, dirs, names in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in tools.IGNORE_DIRS and not d.startswith((".", "_backup")))
        for name in sorted(names):
            if not name.startswith("."):
                files.append(str((Path(directory) / name).relative_to(root)))
                if len(files) >= max(1, min(max_files, 1000)):
                    break
        if len(files) >= max_files:
            break
    context_files = {}
    for name in ("README.md", "package.json", "pyproject.toml",
                 "requirements.txt", "Cargo.toml", "go.mod"):
        candidate = root / name
        if candidate.is_file():
            context_files[name] = candidate.read_text(encoding="utf-8", errors="replace")[:10000]
    return {"root": str(root), "files": files, "truncated": len(files) >= max_files,
            "context_files": context_files, "instructions": get_project_instructions(str(root)),
            "git": git_status(str(root))}


def project_root(target: Path) -> Path:
    """Find a Git root inside the configured workspace, otherwise the workspace/target."""
    directory = target if target.is_dir() else target.parent
    workspace = tools.resolve_path('.')
    boundary = workspace if directory.is_relative_to(workspace) else directory
    for candidate in (directory, *directory.parents):
        if (candidate / '.git').exists():
            return candidate
        if candidate == boundary:
            break
    return boundary


def get_project_instructions(path: str = '.', project_path: str = '', max_characters: int = 32000) -> dict:
    """Discover scoped instructions for a target file/directory, from project root down.
    In each folder prefer the first nonempty AGENTS.override.md or AGENTS.md; also include
    CLAUDE.md. Later folders are more specific. User requests take precedence over files.
    No instructions are executed. Explicit project_path controls the discovery boundary."""
    target = tools.resolve_path(path)
    directory = target if target.is_dir() else target.parent
    root = tools.resolve_path(project_path) if project_path else project_root(target)
    if not root.is_dir() or not directory.is_dir() or not directory.is_relative_to(root):
        raise ToolFailure('instruction_scope_invalid', 'Целевой файл должен находиться внутри существующей папки проекта')
    chain = [root]
    current = root
    for part in directory.relative_to(root).parts:
        current = current / part
        chain.append(current)
    budget = max(1000, min(max_characters, 100000))
    sources, skipped = [], []
    for folder in chain:
        chosen = []
        for name in ('AGENTS.override.md', 'AGENTS.md'):
            candidate = folder / name
            if candidate.is_file():
                with candidate.open(encoding='utf-8-sig', errors='replace') as handle:
                    text = handle.read(100001)
                if text.strip():
                    chosen.append((candidate, text))
                    break
        candidate = folder / 'CLAUDE.md'
        if candidate.is_file():
            with candidate.open(encoding='utf-8-sig', errors='replace') as handle:
                text = handle.read(100001)
            if text.strip():
                chosen.append((candidate, text))
        for candidate, text in chosen:
            if budget <= 0:
                skipped.append(str(candidate))
                continue
            sources.append({'path': str(candidate), 'scope': str(folder), 'order': len(sources),
                            'content': text[:budget], 'truncated': len(text) > budget})
            budget -= min(len(text), budget)
    return {'target': str(target), 'project_root': str(root), 'sources': sources,
            'skipped_sources': skipped, 'truncated': bool(skipped) or any(s['truncated'] for s in sources),
            'precedence': 'Explicit user instructions first; nearer folders refine parent rules; AGENTS.override.md replaces AGENTS.md in its folder. CLAUDE.md is additional project guidance.'}


def read_files(paths: list[str], start_line: int = 1, lines_per_file: int = 200,
               max_characters: int = 30000) -> dict:
    """Read multiple text files with SHA-256 and explicit continuation lines.
    Use the SHA with apply_edits to avoid overwriting files changed since reading."""
    if len(paths) > 20:
        raise ToolFailure("too_many_files", "За один вызов доступно до 20 файлов")
    budget = max(1000, min(max_characters, 100000))
    output = []
    for name in paths:
        path = tools.resolve_path(name)
        content = path.read_bytes()
        if b"\0" in content[:8192]:
            raise ToolFailure("binary_file", f"{name}: это двоичный файл")
        text = content.decode("utf-8-sig", errors="replace")
        lines = text.splitlines()
        start = max(1, start_line)
        end = min(len(lines), start - 1 + max(1, min(lines_per_file, 2000)))
        chosen = "\n".join(f"{i + start}: {line}" for i, line in enumerate(lines[start - 1:end]))
        if len(chosen) > budget:
            selected = []
            for i, line in enumerate(lines[start - 1:end]):
                formatted = f"{i + start}: {line}"
                if sum(len(s) + 1 for s in selected) + len(formatted) > budget:
                    break
                selected.append(formatted)
            chosen, end = "\n".join(selected), start - 1 + len(selected)
        output.append({"path": str(path), "sha256": hashlib.sha256(content).hexdigest(),
                       "total_lines": len(lines), "start_line": start, "end_line": end,
                       "content": chosen, "next_line": end + 1 if end < len(lines) else None})
        budget -= len(chosen)
        if budget <= 100:
            break
    return {"files": output, "remaining_paths": paths[len(output):]}


def search_code(query: str, path: str = ".", glob: str = "*", regex: bool = False,
                context_lines: int = 2, limit: int = 50) -> dict:
    """Search project text with ripgrep when installed, including nearby lines.
    Results are bounded and include file/line provenance."""
    root = tools.resolve_path(path)
    count = max(1, min(limit, 300))
    rg = shutil.which("rg")
    if not rg:
        return {"engine": "python", "results": tools.grep_search(query, str(root), regex,
                False, glob, count), "hint": "Установите ripgrep для ускорения поиска"}
    command = [rg, "--json", "--max-count", str(count), "--context", str(max(0, min(context_lines, 8))),
               "--glob", glob, "--glob", "!_backup*/**"]
    if not regex:
        command.append("--fixed-strings")
    command.extend(["--", query, str(root)])
    proc = subprocess.run(command, capture_output=True, timeout=30, encoding="utf-8", errors="replace")
    if proc.returncode not in (0, 1):
        raise ToolFailure("search_failed", proc.stderr[:4000])
    results = []
    for line in proc.stdout.splitlines():
        message = json.loads(line)
        if message["type"] in ("match", "context"):
            data = message["data"]
            results.append({"path": data["path"].get("text", ""), "line": data["line_number"],
                            "text": data["lines"].get("text", "")[:2000], "kind": message["type"]})
            if sum(r["kind"] == "match" for r in results) >= count:
                break
    return {"engine": "ripgrep", "results": results, "limited": sum(r["kind"] == "match" for r in results) >= count}


def apply_edits(edits: list[dict], operation_id: str = "", task_id: str = "") -> dict:
    """Atomically apply text edits across files. Each edit: path, expected_sha256 (sha256 from
    read_file/read_files/write_file), and either content or target_text+replacement_text
    (replace_all=true for every occurrence). Several edits of one file run in order; the hash
    is checked on its first edit. CRLF/LF differences are ignored when matching and the file
    keeps its line endings. Errors name the cause (not found / not unique / changed) and
    return current_sha256. Nothing is written unless every edit applies."""
    if not edits or len(edits) > 50:
        raise ToolFailure("invalid_edits", "Передайте от 1 до 50 изменений")
    operation_id = operation_id or uuid.uuid4().hex
    digest = hashlib.sha256(json.dumps(edits, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    with runtime.operation_lock, tools.file_lock:
        try:
            old_operation = runtime.store().get("operation", operation_id)
        except ToolFailure:
            old_operation = None
        if old_operation:
            if old_operation.get("code_hash") != digest or old_operation["task_id"] != task_id:
                raise ToolFailure("operation_conflict", "operation_id уже использован для других правок")
            if old_operation["status"] == "complete":
                return dict(old_operation["result"], reused=True)
            raise ToolFailure("operation_not_repeatable", "Операция уже запускалась; проверьте её статус")
        if task_id:
            runtime.store().get("task", task_id)
        files = {}  # path -> {old bytes, normalized text, newline, bom, replacements}
        for number, edit in enumerate(edits, 1):
            if not isinstance(edit, dict) or not edit.get("path"):
                raise ToolFailure("invalid_edits", f"Правка {number}: укажите path")
            path = tools.resolve_path(edit["path"])
            state = files.get(path)
            if state is None:
                old = path.read_bytes() if path.exists() else None
                current = hashlib.sha256(old).hexdigest() if old is not None else None
                if old is not None and current != edit.get("expected_sha256"):
                    raise ToolFailure("file_changed", f"{path.name}: SHA-256 не совпадает с expected_sha256; файл изменился после чтения",
                                      path=str(path), edit=number, current_sha256=current,
                                      expected_sha256=edit.get("expected_sha256"))
                try:
                    text, bom = tools.decode_text(old) if old is not None else ("", False)
                except UnicodeDecodeError:
                    raise ToolFailure("not_utf8", f"{path.name}: файл не в UTF-8", path=str(path), current_sha256=current)
                state = files[path] = {"old": old, "current_sha256": current, "text": text.replace("\r\n", "\n"),
                                       "newline": tools.line_ending(text) if old is not None else "\n",
                                       "bom": bom, "replacements": 0}
            elif edit.get("expected_sha256") and edit["expected_sha256"] != state["current_sha256"]:
                raise ToolFailure("file_changed", f"{path.name}: у правок одного файла разные expected_sha256",
                                  path=str(path), edit=number, current_sha256=state["current_sha256"])
            if "content" in edit:
                # A full replacement is written exactly as given (its own line endings).
                state.update(text=edit["content"].replace("\r\n", "\n"), newline="\r\n" if "\r\n" in edit["content"] else "\n",
                             replacements=state["replacements"] + 1)
                continue
            target = str(edit.get("target_text", "")).replace("\r\n", "\n")
            replacement = str(edit.get("replacement_text", "")).replace("\r\n", "\n")
            if not target:
                raise ToolFailure("invalid_edits", f"Правка {number}: укажите target_text или content", path=str(path))
            count = state["text"].count(target)
            if count == 0:
                raise ToolFailure("edit_target_not_found",
                                  f"{path.name}: target_text не найден (правка {number})." + tools.candidate_lines_hint(state["text"], target),
                                  path=str(path), edit=number, current_sha256=state["current_sha256"])
            if count > 1 and not edit.get("replace_all"):
                raise ToolFailure("edit_not_unique",
                                  f"{path.name}: target_text встречается {count} раз(а), строки "
                                  f"{', '.join(map(str, tools.occurrence_lines(state['text'], target)))} (правка {number}). "
                                  "Добавьте соседние строки или replace_all=true.",
                                  path=str(path), edit=number, occurrences=count, current_sha256=state["current_sha256"])
            state["text"] = state["text"].replace(target, replacement) if edit.get("replace_all") else state["text"].replace(target, replacement, 1)
            state["replacements"] += count if edit.get("replace_all") else 1
        staged = [(path, state["old"], tools.encode_text(state["text"], state["newline"], state["bom"]))
                  for path, state in files.items()]
        record = runtime.store().put("operation", {"status": "running", "code_hash": digest,
                                                  "kind": "file_edits"}, operation_id, task_id)
        written, temporary = [], None
        try:
            for path, old, content in staged:
                path.parent.mkdir(parents=True, exist_ok=True)
                temporary = path.with_name(path.name + ".agentbox-" + operation_id + ".tmp")
                temporary.write_bytes(content)
                os.replace(temporary, path)
                written.append((path, old))
            result = {"operation_id": operation_id, "files": [
                {"path": str(path), "sha256": hashlib.sha256(content).hexdigest(), "created": old is None,
                 "replacements": files[path]["replacements"]}
                for path, old, content in staged], "reused": False}
            runtime.store().put("operation", dict(record, status="complete", result=result), operation_id, task_id)
            return result
        except Exception:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
            for path, old in reversed(written):
                if old is None:
                    path.unlink(missing_ok=True)
                else:
                    path.write_bytes(old)
            runtime.store().put("operation", dict(record, status="failed"), operation_id, task_id)
            raise


def _git(arguments: list[str], path: str = ".") -> dict:
    root = tools.resolve_path(path)
    try:
        result = subprocess.run(["git", "-C", str(root), *arguments], capture_output=True,
                                encoding="utf-8", errors="replace", timeout=30)
        return {"exit_code": result.returncode, "stdout": result.stdout[:50000], "stderr": result.stderr[:8000]}
    except FileNotFoundError:
        return {"exit_code": -1, "stderr": "Git не установлен", "stdout": ""}


def git_status(path: str = ".") -> dict:
    """Read Git branch/status without changing the repository."""
    return _git(["status", "--short", "--branch"], path)


def git_diff(path: str = ".", staged: bool = False, file: str = "") -> dict:
    """Read the actual diff after edits; optionally staged changes or one file."""
    args = ["diff", "--no-ext-diff"]
    if staged:
        args.append("--cached")
    if file:
        args.extend(["--", file])
    return _git(args, path)


@contextmanager
def _command_invocation(command: str):
    environment = os.environ.copy()
    if platform.system() == "Windows":
        # A BOM is required for Unicode .ps1 source in PowerShell 5.1. -File also
        # avoids -Command's native-code mapping, CLIXML and command-line size limit.
        script = """$abEncoding = New-Object System.Text.UTF8Encoding($false)
[Console]::InputEncoding = $abEncoding
[Console]::OutputEncoding = $abEncoding
$OutputEncoding = $abEncoding
$ProgressPreference = 'SilentlyContinue'
$global:LASTEXITCODE = $null
$script:abSucceeded = $true
$script:abHadError = $false
try {
& {
""" + command + """
$script:abSucceeded = $?
} 2>&1 | ForEach-Object {
    if ($_ -is [System.Management.Automation.ErrorRecord]) {
        if ($_.FullyQualifiedErrorId -notlike 'NativeCommandError*') { $script:abHadError = $true }
        [Console]::Error.WriteLine($_.ToString())
    } else { $_ }
}
$abBlockSucceeded = $?
} catch {
    $abBlockSucceeded = $false
    $script:abHadError = $true
    [Console]::Error.WriteLine($_.Exception.Message)
}
$abNativeExit = $global:LASTEXITCODE
if ($null -ne $abNativeExit) {
    if ($abNativeExit -ne 0) { exit $abNativeExit }
    if (-not $abBlockSucceeded -or $script:abHadError) { exit 1 }
    exit 0
}
if (-not $abBlockSucceeded -or -not $script:abSucceeded -or $script:abHadError) { exit 1 }
exit 0
"""
        environment["PYTHONUTF8"] = "1"
        environment["PYTHONIOENCODING"] = "utf-8"
        with tempfile.TemporaryDirectory(prefix="command-", dir=runtime.store().directory / "logs") as temporary:
            path = Path(temporary) / "command.ps1"
            path.write_text(script, encoding="utf-8-sig")
            yield ["powershell", "-NoLogo", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(path)], environment
    else:
        yield ["bash", "-c", command], environment


def run_command(command: str, cwd: str = "", timeout: int = 60) -> dict:
    """Execute UTF-8 PowerShell/bash and preserve exact native/explicit exit codes.
    Long commands: start_job(tool_name='run_command', arguments={...}).
    Shell execution has current user's OS permissions, including in the code profile."""
    from job_manager import cancellation_event
    root = tools.resolve_path(cwd or ".")
    if not root.is_dir():
        raise ToolFailure("directory_not_found", "Рабочая папка не существует")
    began = time.monotonic()
    log_path = runtime.store().directory / "logs" / ("command-" + uuid.uuid4().hex + ".log")
    cancel = cancellation_event()
    with _command_invocation(command) as (argv, environment), log_path.open("w+b") as output:
        process = subprocess.Popen(argv, cwd=root, stdout=output, stderr=subprocess.STDOUT, env=environment,
                                   creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        reason = ""
        while process.poll() is None:
            if cancel and cancel.is_set():
                reason = "cancelled"
                break
            if time.monotonic() - began > max(1, min(timeout, 3600)):
                reason = "timeout"
                break
            time.sleep(.08)
        if reason:
            try:
                owner = psutil.Process(process.pid)
                for child in owner.children(recursive=True):
                    try: child.kill()
                    except psutil.Error: pass
                owner.kill()
            except psutil.Error:
                pass
        process.wait(timeout=10)
        output.seek(0)
        head = output.read(18000)
        output.seek(0, 2)
        total = output.tell()
        tail = b""
        if total > 18000:
            output.seek(max(18000, total - 12000))
            tail = output.read(12000)
    data = {"exit_code": process.returncode, "duration_seconds": round(time.monotonic() - began, 3),
            "cwd": str(root), "output": (head + (b"\n[... truncated ...]\n" + tail if tail else b"")).decode("utf-8", errors="replace"),
            "output_bytes": total, "log_file": str(log_path), "cancelled": reason == "cancelled"}
    if reason or process.returncode:
        raise ToolFailure("command_" + (reason or "failed"), data["output"] or reason or "Команда завершилась с ошибкой", **data)
    return data


ALL_CODE_TOOLS = [get_project_context, read_files, search_code, apply_edits, git_status, git_diff]
from code_intelligence import inspect_code, get_code_analysis_status
ALL_CODE_TOOLS += [get_project_instructions, inspect_code, get_code_analysis_status]
