"""Read-only Python and TypeScript language analysis; never imports project code."""
from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Literal
from app_config import app_directory
from state_store import ToolFailure
import tools

_python_lock = threading.RLock()


def _typescript_runtime():
    folder = app_directory() / 'bin' / 'code-intelligence'
    if not folder.is_dir() and app_directory().name == 'source':
        folder = app_directory().parent / 'bin' / 'code-intelligence'
    node = folder / ('node.exe' if os.name == 'nt' else 'node')
    executable = str(node) if node.is_file() else shutil.which('node')
    return folder, executable


def get_code_analysis_status() -> dict:
    """Report available local language engines and diagnostic limitations; no project execution."""
    folder, node = _typescript_runtime()
    return {'python': {'available': bool(importlib.util.find_spec('jedi') and importlib.util.find_spec('pyflakes')),
                       'engine': 'Jedi + Pyflakes', 'diagnostics': 'syntax, undefined names, unused imports; no full Python type checking'},
            'typescript_javascript': {'available': bool(node and (folder / 'analyze.cjs').is_file()
                                     and (folder / 'node_modules/typescript/lib/typescript.js').is_file()),
                                     'engine': 'TypeScript Language Service', 'node': node,
                                     'diagnostics': 'syntax and types; depends on project tsconfig and installed project dependencies'}}


def _python_analysis(path: Path, code: str, root: Path, action: str, line: int, column: int) -> dict:
    import jedi
    from jedi.api.environment import InterpreterEnvironment
    from pyflakes.api import check
    from pyflakes.reporter import Reporter

    with _python_lock:
        project = jedi.Project(str(root), sys_path=[str(root), str(root / 'src'), *InterpreterEnvironment().get_sys_path()])
        script = jedi.Script(code=code, path=str(path), project=project, environment=InterpreterEnvironment())
        if action == 'diagnostics':
            items = []
            class DiagnosticReporter(Reporter):
                def unexpectedError(self, filename, message):
                    items.append({'path': filename, 'line': 1, 'column': 1, 'severity': 'error', 'message': message})

                def syntaxError(self, filename, message, lineno, offset, text):
                    items.append({'path': filename, 'line': lineno, 'column': max(1, offset or 1),
                                  'severity': 'error', 'message': message, 'code': 'SyntaxError'})

                def flake(self, message):
                    name = type(message).__name__
                    items.append({'path': message.filename, 'line': message.lineno, 'column': message.col + 1,
                                  'severity': 'error' if name in ('UndefinedName', 'UndefinedLocal', 'DuplicateArgument') else 'warning',
                                  'code': name, 'message': message.message % message.message_args})
            check(code, str(path), DiagnosticReporter(io.StringIO(), io.StringIO()))
            return {'items': items, 'limitations': 'Python: syntax/name diagnostics, not a full type checker. Dynamic references may be unresolved.'}
        if action == 'symbols':
            names = script.get_names(all_scopes=True, definitions=True, references=False)
        elif action == 'definition':
            names = script.goto(line, column - 1, follow_imports=True)
        else:
            names = script.get_references(line, column - 1, scope='project', include_builtins=False)
        return {'items': [{'name': n.name, 'kind': n.type, 'path': str(n.module_path) if n.module_path else None,
                           'line': n.line, 'column': n.column + 1 if n.column is not None else None,
                           'full_name': n.full_name, 'is_definition': n.is_definition()} for n in names],
                'limitations': 'Static analysis of saved files; dynamic code or missing dependencies can leave references unresolved.'}


def inspect_code(path: str, action: Literal['symbols', 'definition', 'references', 'diagnostics'] = 'symbols',
                 line: int = 1, column: int = 1, project_path: str = '', limit: int = 100) -> dict:
    """Analyze saved Python/TS/JS without executing it: symbols, definition, references, diagnostics.
    Line AND column are 1-based. Point inside an identifier for definition/references.
    Python uses Jedi/Pyflakes; TS/JS uses the bundled TypeScript Language Service and tsconfig.
    Results include file hash and source locations; empty diagnostics never replace tests.
    project_path optionally sets the project root, including for non-Git projects."""
    target = tools.resolve_path(path)
    if not target.is_file():
        raise ToolFailure('file_not_found', 'Файл анализа не найден')
    if target.stat().st_size > 2 * 1024 * 1024:
        raise ToolFailure('analysis_file_too_large', 'Для анализа допустим файл до 2 МБ')
    from code_agent import project_root
    root = tools.resolve_path(project_path) if project_path else project_root(target)
    if not root.is_dir() or not target.is_relative_to(root):
        raise ToolFailure('analysis_scope_invalid', 'Файл должен находиться внутри папки проекта')
    raw = target.read_bytes()
    try:
        code = raw.decode('utf-8-sig')
    except UnicodeDecodeError as error:
        raise ToolFailure('analysis_encoding', 'Анализ поддерживает текстовые файлы UTF-8') from error
    lines = code.splitlines() or ['']
    if action in ('definition', 'references') and (not 1 <= line <= len(lines) or not 1 <= column <= len(lines[line - 1]) + 1):
        raise ToolFailure('analysis_position_invalid', 'Строка и столбец должны указывать внутрь файла (нумерация с 1)')
    suffix = target.suffix.lower()
    try:
        if suffix in ('.py', '.pyi'):
            if not get_code_analysis_status()['python']['available']:
                raise ToolFailure('analysis_dependency_missing', 'Установите зависимости Jedi и Pyflakes из requirements.txt')
            result = _python_analysis(target, code, root, action, line, column)
            engine = 'Jedi + Pyflakes'
        elif suffix in ('.ts', '.tsx', '.js', '.jsx', '.mts', '.cts', '.mjs', '.cjs'):
            if not get_code_analysis_status()['typescript_javascript']['available']:
                raise ToolFailure('analysis_dependency_missing', 'Отсутствует комплект TypeScript в bin/code-intelligence')
            folder, node = _typescript_runtime()
            payload = {'path': str(target), 'root': str(root), 'action': action, 'line': line, 'column': column,
                       'code': code}
            environment = os.environ.copy()
            for name in ('NODE_OPTIONS', 'NODE_PATH'):
                environment.pop(name, None)
            completed = subprocess.run([node, str(folder / 'analyze.cjs')], input=json.dumps(payload),
                capture_output=True, encoding='utf-8', errors='replace', timeout=25, env=environment,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
            if completed.returncode:
                raise ToolFailure('code_analysis_failed', completed.stderr[-4000:] or 'Сбой TypeScript analysis')
            result = json.loads(completed.stdout)
            engine = 'TypeScript Language Service'
        else:
            raise ToolFailure('analysis_language_unsupported', 'Поддерживаются Python, TypeScript и JavaScript')
    except subprocess.TimeoutExpired as error:
        raise ToolFailure('code_analysis_timeout', 'Анализ не завершился за 25 секунд; укажите меньший project_path') from error
    except ToolFailure:
        raise
    except Exception as error:
        raise ToolFailure('code_analysis_failed', str(error)) from error
    count = max(1, min(limit, 500))
    items = result.pop('items')
    return dict(result, engine=engine, path=str(target), project_root=str(root), action=action,
                sha256=hashlib.sha256(raw).hexdigest(), items=items[:count], total_results=len(items),
                limited=len(items) > count)
