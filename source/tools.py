"""
Comprehensive Agent Tools Suite for MCP AgentBox.
Modeled after Claude Code, Antigravity, and Cursor Agent capabilities.
"""

import fnmatch
import os
import platform
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Optional

# Default root workspace directory (can be modified at runtime)
DEFAULT_WORKSPACE = os.path.abspath(os.getcwd())
# Agents may share one workspace: serialize read-modify-write so parallel edits are not lost.
file_lock = threading.RLock()

# Directories to skip by default in directory listing and grep searches
IGNORE_DIRS = {
    ".git",
    "node_modules",
    "__pycache__",
    ".venv",
    "venv",
    ".idea",
    ".vscode",
    "dist",
    "build",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".next",
    ".nuxt",
}


def resolve_path(p: str, workspace: Optional[str] = None) -> Path:
    """Resolve a path the way a developer at the keyboard would: relative paths start in the
    agent's workspace, absolute paths may point anywhere on the computer."""
    import runtime
    base = Path(workspace or runtime.config().workspace or DEFAULT_WORKSPACE).resolve()
    target = Path(p).expanduser()
    return target.resolve() if target.is_absolute() else (base / target).resolve()


def decode_text(raw: bytes) -> tuple[str, bool]:
    """UTF-8 text without a BOM, plus whether the file had one."""
    bom = raw.startswith(b"\xef\xbb\xbf")
    return raw.decode("utf-8-sig"), bom


def line_ending(text: str) -> str:
    """The file's dominant line ending, so edits do not convert the whole file."""
    crlf = text.count("\r\n")
    return "\r\n" if crlf and crlf >= text.count("\n") - crlf else "\n"


def encode_text(text: str, newline: str, bom: bool) -> bytes:
    text = text.replace("\r\n", "\n")
    if newline == "\r\n":
        text = text.replace("\n", "\r\n")
    return (b"\xef\xbb\xbf" if bom else b"") + text.encode("utf-8")


def sha256_bytes(data: bytes) -> str:
    import hashlib
    return hashlib.sha256(data).hexdigest()


def format_size(bytes_size: int) -> str:
    """Convert bytes to human-readable string."""
    for unit in ["B", "KB", "MB", "GB"]:
        if bytes_size < 1024.0:
            return f"{bytes_size:.1f} {unit}"
        bytes_size /= 1024.0
    return f"{bytes_size:.1f} TB"


def run_command(command: str, cwd: str = "", timeout: int = 60) -> str:
    """
    Execute a shell command (PowerShell on Windows, bash on Unix) with timeout.
    Returns exit code, execution time, stdout, and stderr.
    Intelligently truncates excessive output to keep LLM context clean.

    Args:
        command: The command line to execute.
        cwd: Directory where the command will be executed. Defaults to workspace root.
        timeout: Execution timeout in seconds (default 60, max 600).
    """
    target_cwd = resolve_path(cwd) if cwd else resolve_path(".")
    if not target_cwd.exists():
        return f"Error: Working directory '{target_cwd}' does not exist."

    timeout = max(1, min(timeout, 600))
    start_time = time.time()

    is_windows = platform.system() == "Windows"
    if is_windows:
        shell_cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", command]
    else:
        shell_cmd = ["bash", "-c", command]

    try:
        proc = subprocess.run(
            shell_cmd,
            cwd=str(target_cwd),
            capture_output=True,
            text=True,
            timeout=timeout,
            encoding="utf-8",
            errors="replace"
        )
        duration = time.time() - start_time
        stdout = proc.stdout or ""
        stderr = proc.stderr or ""
        exit_code = proc.returncode

        # Smart truncation if output is too long (> 24,000 characters)
        max_chars = 24000
        truncated_note = ""
        combined_output = stdout
        if len(combined_output) > max_chars:
            head = combined_output[:12000]
            tail = combined_output[-12000:]
            truncated_note = f"\n[... Output truncated: {len(combined_output)} total characters. Showing first 12,000 and last 12,000 characters ...]\n"
            stdout = f"{head}{truncated_note}{tail}"

        result_lines = [
            f"[Process exited with code {exit_code} in {duration:.2f}s | CWD: {target_cwd}]",
        ]
        if stdout.strip():
            result_lines.append(f"--- STDOUT ---\n{stdout.rstrip()}")
        if stderr.strip():
            result_lines.append(f"--- STDERR ---\n{stderr.rstrip()}")
        if not stdout.strip() and not stderr.strip():
            result_lines.append("(No output produced)")

        return "\n".join(result_lines)

    except subprocess.TimeoutExpired:
        duration = time.time() - start_time
        return f"Error: Command timed out after {timeout} seconds (duration {duration:.2f}s)."
    except Exception as e:
        return f"Execution failed with error: {str(e)}"


READ_FILE_MAX_CHARACTERS = 60000


def read_file(path: str, start_line: Optional[int] = None, end_line: Optional[int] = None, numbered: bool = True) -> str:
    """
    Read a text file with line numbers. The header shows sha256 for apply_edits.
    Long reads stop at about 60 000 characters and say which start_line continues.

    Args:
        path: Path to the file.
        start_line: Optional starting line (1-indexed, inclusive).
        end_line: Optional ending line (1-indexed, inclusive).
        numbered: Whether to prefix lines with line numbers (default True).
    """
    target = resolve_path(path)
    if not target.exists():
        return f"Error: File '{path}' does not exist (resolved: {target})."
    if target.is_dir():
        return f"Error: '{path}' is a directory, not a file."

    raw = target.read_bytes()
    # Try common encodings
    content = None
    for enc in ["utf-8-sig", "cp1251", "iso-8859-1"]:
        try:
            content = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue

    if content is None or "\0" in content[:8192]:
        return f"Error: Unable to decode file '{path}'. It may be a binary file."

    lines = content.splitlines()
    total_lines = len(lines)

    start = max(1, start_line) if start_line is not None else 1
    end = min(total_lines, end_line) if end_line is not None else total_lines

    if start > total_lines and total_lines:
        return f"Error: start_line ({start}) exceeds total lines in file ({total_lines})."

    sliced_lines = lines[start - 1 : end]
    width = len(str(end))
    formatted, used = [], 0
    for i, line in enumerate(sliced_lines):
        item = f"{i + start:>{width}} | {line}" if numbered else line
        if formatted and used + len(item) + 1 > READ_FILE_MAX_CHARACTERS:
            break
        formatted.append(item)
        used += len(item) + 1
    shown_end = start + len(formatted) - 1
    more = f" | more: start_line={shown_end + 1}" if shown_end < end else ""
    endings = "CRLF" if line_ending(content) == "\r\n" else "LF"
    header = (f"[{target.name} | Lines {start}-{shown_end} of {total_lines} | Size: {format_size(len(raw))} | "
              f"{endings} | sha256: {sha256_bytes(raw)}{more}]\n")
    return header + "\n".join(formatted)


def write_file(path: str, content: str, overwrite: bool = True) -> str:
    """
    Create or overwrite a UTF-8 file, creating parent folders. Line endings are written as
    given; an existing file keeps its CRLF/LF style and BOM. Returns sha256 for apply_edits.

    Args:
        path: Path to the file.
        content: The text content to write.
        overwrite: Overwrite if file already exists (default True).
    """
    target = resolve_path(path)
    with file_lock:
        if target.exists() and not overwrite:
            return f"Error: File '{path}' already exists and overwrite is set to False."
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            data = content.encode("utf-8")
            if target.is_file():
                try:
                    old_text, bom = decode_text(target.read_bytes())
                    data = encode_text(content, line_ending(old_text), bom)
                except UnicodeDecodeError:
                    pass  # Not UTF-8 before: write the new text exactly as given.
            target.write_bytes(data)
        except Exception as e:
            return f"Error writing file '{path}': {str(e)}"
    return (f"Successfully wrote {len(content.splitlines())} lines ({format_size(len(data))}) to '{target}'. "
            f"sha256: {sha256_bytes(data)}")


def edit_file(path: str, target_text: str, replacement_text: str, allow_multiple: bool = False) -> str:
    """
    Surgically replace exact target_text with replacement_text in a file without rewriting everything.
    Similar to Claude Code diff replacement.

    Args:
        path: Path to the file.
        target_text: Exact string to be replaced.
        replacement_text: New string to put in place.
        allow_multiple: Whether to replace all occurrences if found more than once (default False).
    """
    target = resolve_path(path)
    with file_lock:
        return _edit_file(target, path, target_text, replacement_text, allow_multiple)


def _edit_file(target: Path, path: str, target_text: str, replacement_text: str, allow_multiple: bool) -> str:
    if not target.exists():
        return f"Error: File '{path}' does not exist."
    if target.is_dir():
        return f"Error: '{path}' is a directory."

    try:
        content, bom = decode_text(target.read_bytes())
    except Exception as e:
        return f"Error reading file '{path}': {str(e)}"

    # Compare with LF on both sides; write back with the file's own line endings and BOM.
    newline = line_ending(content)
    content_normalized = content.replace("\r\n", "\n")
    target_normalized = target_text.replace("\r\n", "\n")
    replacement_normalized = replacement_text.replace("\r\n", "\n")

    occurrences = content_normalized.count(target_normalized) if target_normalized else 0

    if occurrences == 0:
        return (
            f"Error: target_text was not found in '{path}'. "
            f"Ensure whitespace, indentation, and surrounding lines match exactly."
            + candidate_lines_hint(content_normalized, target_normalized)
        )

    if occurrences > 1 and not allow_multiple:
        return (
            f"Error: target_text occurs {occurrences} times in '{path}' (lines "
            f"{', '.join(map(str, occurrence_lines(content_normalized, target_normalized)))}). "
            f"Please include more surrounding context lines to uniquely identify the block, "
            f"or set allow_multiple=True."
        )

    # Perform replacement
    if allow_multiple:
        new_content = content_normalized.replace(target_normalized, replacement_normalized)
    else:
        new_content = content_normalized.replace(target_normalized, replacement_normalized, 1)

    data = encode_text(new_content, newline, bom)
    target.write_bytes(data)

    return f"Successfully replaced {occurrences} occurrence(s) in '{target.name}'. sha256: {sha256_bytes(data)}"


def occurrence_lines(text: str, fragment: str, limit: int = 10) -> list[int]:
    lines, position = [], text.find(fragment)
    while position != -1 and len(lines) < limit:
        lines.append(text.count("\n", 0, position) + 1)
        position = text.find(fragment, position + 1)
    return lines


def candidate_lines_hint(text: str, fragment: str) -> str:
    """Where the fragment's first non-empty line occurs, to fix indentation or a stale copy."""
    first = next((line.strip() for line in fragment.split("\n") if line.strip()), "")
    if not first:
        return ""
    found = [number for number, line in enumerate(text.split("\n"), 1) if first in line][:10]
    if not found:
        return " Its first line was not found either: re-read the file."
    return f" Its first line occurs at line(s) {', '.join(map(str, found))}: compare the following lines."


def list_directory(path: str = ".", recursive: bool = False, max_depth: int = 2, show_hidden: bool = False,
                   max_entries: int = 300) -> str:
    """
    List files and directories with sizes. Stops after max_entries lines (default 300) and
    reports how many entries were left out; narrow path or max_depth to see them.

    Args:
        path: Directory path to list (defaults to current directory).
        recursive: Whether to list subdirectories recursively (default False).
        max_depth: Maximum recursion depth when recursive is True (default 2).
        show_hidden: Show hidden files and ignored directories (default False).
        max_entries: Maximum number of listed entries (default 300, up to 5000).
    """
    target = resolve_path(path)
    if not target.exists():
        return f"Error: Directory '{path}' does not exist."
    if not target.is_dir():
        return f"Error: '{path}' is a file, not a directory."

    limit = max(1, min(int(max_entries), 5000))
    results = [f"[Directory: {target}]"]
    omitted = [0]

    def walk_dir(current: Path, depth: int):
        if depth > max_depth:
            return
        try:
            entries = sorted(list(current.iterdir()), key=lambda e: (not e.is_dir(), e.name.lower()))
        except PermissionError:
            results.append(f"{'  ' * depth}[Permission Denied]: {current.name}")
            return

        for entry in entries:
            if not show_hidden:
                if entry.name.startswith(".") or entry.name in IGNORE_DIRS:
                    continue
            if len(results) > limit:
                omitted[0] += 1
                continue

            prefix = "  " * depth
            if entry.is_dir():
                results.append(f"{prefix}[DIR]  {entry.name}/")
                if recursive:
                    walk_dir(entry, depth + 1)
            else:
                try:
                    stat = entry.stat()
                    size_str = format_size(stat.st_size)
                    results.append(f"{prefix}[FILE] {entry.name:<30} ({size_str})")
                except Exception:
                    results.append(f"{prefix}[FILE] {entry.name}")

    walk_dir(target, 0)
    if omitted[0]:
        results.append(f"[... at least {omitted[0]} more entries not shown (max_entries={limit}); "
                       f"list a subfolder or lower max_depth ...]")
    return "\n".join(results)


def find_files(pattern: str, path: str = ".", max_results: int = 50) -> str:
    """
    Find files matching a glob pattern (e.g. '*.py', '**/*.tsx', '*config*').

    Args:
        pattern: The wildcard or glob pattern.
        path: The root directory to search from (default '.').
        max_results: Max results to return (default 50).
    """
    target = resolve_path(path)
    if not target.exists():
        return f"Error: Directory '{path}' does not exist."

    matches = []
    for root, dirs, files in os.walk(target):
        # Filter ignored directories in-place
        dirs[:] = [d for d in dirs if d not in IGNORE_DIRS and not d.startswith(".")]

        for file in files:
            if fnmatch.fnmatch(file, pattern) or fnmatch.fnmatch(os.path.join(root, file), pattern):
                rel = os.path.relpath(os.path.join(root, file), target)
                matches.append(rel)
                if len(matches) >= max_results:
                    break
        if len(matches) >= max_results:
            break

    if not matches:
        return f"No files matching '{pattern}' found in '{target}'."

    output = [f"Found {len(matches)} match(es) for '{pattern}' in '{target}':"]
    for m in matches:
        output.append(f"  - {m}")
    if len(matches) >= max_results:
        output.append(f"[Capped at {max_results} results]")
    return "\n".join(output)


def grep_search(
    query: str,
    path: str = ".",
    is_regex: bool = False,
    case_sensitive: bool = False,
    file_pattern: str = "*",
    max_results: int = 50
) -> str:
    """
    Search file contents across a directory tree for a string or regex pattern.

    Args:
        query: Search string or regular expression.
        path: Root directory to search within (default '.').
        is_regex: Whether query is a regular expression (default False).
        case_sensitive: Perform case-sensitive search (default False).
        file_pattern: Filter files by glob pattern (e.g. '*.py', '*.ts').
        max_results: Maximum matching lines to return (default 50).
    """
    target = resolve_path(path)
    if not target.exists():
        return f"Error: Path '{path}' does not exist."

    flags = 0 if case_sensitive else re.IGNORECASE
    try:
        pattern = re.compile(query if is_regex else re.escape(query), flags)
    except re.error as e:
        return f"Invalid regex pattern: {str(e)}"

    matches = []
    search_files_list = []

    if target.is_file():
        search_files_list.append(target)
    else:
        for root, dirs, files in os.walk(target):
            dirs[:] = [d for d in dirs if d not in IGNORE_DIRS and not d.startswith(".")]
            for f in files:
                if fnmatch.fnmatch(f, file_pattern):
                    search_files_list.append(Path(root) / f)

    for file_path in search_files_list:
        try:
            with open(file_path, "r", encoding="utf-8", errors="ignore") as f:
                for line_no, line in enumerate(f, 1):
                    if pattern.search(line):
                        rel_path = os.path.relpath(file_path, target if target.is_dir() else target.parent)
                        clean_line = line.strip()
                        if len(clean_line) > 150:
                            clean_line = clean_line[:150] + "..."
                        matches.append(f"{rel_path}:{line_no}: {clean_line}")
                        if len(matches) >= max_results:
                            break
        except Exception:
            continue
        if len(matches) >= max_results:
            break

    if not matches:
        return f"No matches found for '{query}' in '{target}'."

    res = [f"Found {len(matches)} match(es) for '{query}':"]
    res.extend(matches)
    if len(matches) >= max_results:
        res.append(f"[Capped at {max_results} results]")
    return "\n".join(res)


def get_file_info(path: str) -> str:
    """
    Get detailed metadata for a file or directory.

    Args:
        path: Path to inspect.
    """
    target = resolve_path(path)
    if not target.exists():
        return f"Error: Path '{path}' does not exist."

    stat = target.stat()
    mtime = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stat.st_mtime))
    ctime = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(stat.st_ctime))

    lines = [
        f"Path: {target}",
        f"Type: {'Directory' if target.is_dir() else 'File'}",
        f"Size: {format_size(stat.st_size)} ({stat.st_size} bytes)",
        f"Modified: {mtime}",
        f"Created: {ctime}",
    ]

    if target.is_file():
        try:
            with open(target, "r", encoding="utf-8", errors="ignore") as f:
                line_count = sum(1 for _ in f)
            lines.append(f"Line count: {line_count}")
        except Exception:
            pass

    return "\n".join(lines)


def manage_file(action: str, path: str, destination: str = "") -> str:
    """
    Perform file operations: delete, copy, or move.

    Args:
        action: One of 'delete', 'copy', 'move', 'exists'.
        path: Source file or directory path.
        destination: Destination path (required for copy and move).
    """
    action = action.lower().strip()
    target = resolve_path(path)

    if action == "exists":
        return f"Exists: {target.exists()} (is_dir: {target.is_dir() if target.exists() else False})"

    if not target.exists():
        return f"Error: Source '{path}' does not exist."

    if action == "delete":
        try:
            if target.is_dir():
                shutil.rmtree(target)
                return f"Successfully deleted directory '{target}'."
            else:
                target.unlink()
                return f"Successfully deleted file '{target}'."
        except Exception as e:
            return f"Error deleting '{path}': {str(e)}"

    if action in ("copy", "move"):
        if not destination:
            return f"Error: 'destination' is required for action '{action}'."
        dest = resolve_path(destination)
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            if action == "copy":
                if target.is_dir():
                    shutil.copytree(target, dest)
                else:
                    shutil.copy2(target, dest)
                return f"Successfully copied '{target}' to '{dest}'."
            elif action == "move":
                shutil.move(str(target), str(dest))
                return f"Successfully moved '{target}' to '{dest}'."
        except Exception as e:
            return f"Error executing {action}: {str(e)}"

    return f"Error: Unknown action '{action}'. Valid actions: delete, copy, move, exists."


def get_system_info() -> str:
    """
    Get comprehensive system and environment information.
    Provides the LLM agent with full context about the operating system, shell, runtimes, and git.
    """
    info = []
    info.append("=== SYSTEM ENVIRONMENT ===")
    info.append(f"OS: {platform.system()} {platform.release()} ({platform.version()})")
    info.append(f"Architecture: {platform.machine()} / {platform.processor()}")
    info.append(f"Current User: {os.getlogin() if hasattr(os, 'getlogin') else 'unknown'}")
    workspace = resolve_path('.')
    info.append(f"Working Directory: {workspace}")

    # Python version
    import sys
    info.append(f"Python: {sys.version.split()[0]} ({sys.executable})")

    # Node.js version check
    try:
        node_ver = subprocess.run(["node", "-v"], capture_output=True, text=True, timeout=5).stdout.strip()
        info.append(f"Node.js: {node_ver}")
    except Exception:
        info.append("Node.js: Not installed / not in PATH")

    # Git branch & status
    try:
        git_branch = subprocess.run(["git", "branch", "--show-current"], cwd=workspace, capture_output=True, text=True, timeout=5).stdout.strip()
        if git_branch:
            info.append(f"Git Branch: {git_branch}")
            git_status = subprocess.run(["git", "status", "--short"], cwd=workspace, capture_output=True, text=True, timeout=5).stdout.strip()
            changes_count = len(git_status.splitlines()) if git_status else 0
            info.append(f"Git Uncommitted Changes: {changes_count} file(s)")
    except Exception:
        pass

    # Disk usage
    try:
        usage = shutil.disk_usage(workspace)
        info.append(f"Disk Space: {format_size(usage.free)} free of {format_size(usage.total)}")
    except Exception:
        pass

    return "\n".join(info)
