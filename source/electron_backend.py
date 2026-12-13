"""Headless sidecar for Electron. Private JSON-line bridge never listens on a port."""
from __future__ import annotations

import argparse
import base64
import io
import json
import os
import secrets
import socket
import sys
from dataclasses import asdict, replace
from pathlib import Path


PROFILE_KEYS = ('id', 'name', 'token', 'enabled', 'model', 'workspace', 'access_mode', 'blender_host', 'blender_port')


def bridge():
    from app_config import AppConfig, load_config, save_config, data_directory, app_directory
    from state_store import StateStore
    from server import available_tool_groups, get_active_tools
    from task_tools import AGENT_INSTRUCTIONS, VIKTOR_MASTER_PROMPT
    from task_quality import MASTER_PROMPT
    from PIL import Image, ImageOps

    directory = data_directory(); directory.mkdir(parents=True, exist_ok=True)
    store = StateStore(directory)
    path = directory / 'config.json'
    config = load_config(path)
    if not path.exists():
        config.workspace = str(directory.parent / 'Workspace')
        save_config(config, path)

    def stores():
        from agent_profiles import profiles
        return [(p, store if p['id'] == 'default' else StateStore(directory / 'profiles' / p['id'])) for p in profiles(config)]

    def records(kind, limit=100):
        items = [dict(r, profile_id=p['id'], profile_name=p['name'])
                 for p, db in stores() for r in db.list(kind, limit=limit, order_updated=True)]
        return sorted(items, key=lambda r: r['updated_at'], reverse=True)[:limit]

    def find_record(kind, record_id):
        from state_store import ToolFailure
        for profile, db in stores():
            try:
                return dict(db.get(kind, record_id), profile_id=profile['id'], profile_name=profile['name'])
            except ToolFailure:
                pass
        raise ValueError('Запись не найдена')

    def image(record, size):
        file = Path(record.get('path', ''))
        if not file.is_absolute(): file = directory / 'artifacts' / file
        if record.get('mime_type', '').startswith('image/') and file.is_file():
            try:
                with Image.open(file) as original:
                    preview = ImageOps.exif_transpose(original).convert('RGB')
                    preview.thumbnail((size, size))
                    output = io.BytesIO(); preview.save(output, format='JPEG', quality=85)
                    return 'data:image/jpeg;base64,' + base64.b64encode(output.getvalue()).decode('ascii')
            except (OSError, ValueError): pass
        return None

    def dispatch(action, payload):
        nonlocal config
        if action == 'bootstrap':
            config = load_config(path)
            return {'config': asdict(config), 'directory': str(directory), 'instructions': AGENT_INSTRUCTIONS,
                    'master_prompt': MASTER_PROMPT, 'viktor_prompt': VIKTOR_MASTER_PROMPT,
                    'tools': [{'name': fn.__name__, 'group': group, 'description': (fn.__doc__ or '').strip().split('\n')[0]}
                              for group, functions in available_tool_groups().items() for fn in functions]}
        if action == 'save-config':
            if not isinstance(payload, dict): raise ValueError('Некорректные настройки')
            allowed = set(AppConfig.__dataclass_fields__) - {'version', 'bearer_token'}
            new = replace(config, **{key: value for key, value in payload.items() if key in allowed})
            saved_profiles = {p['id']: p for p in config.agent_profiles}
            if not isinstance(new.agent_profiles, list) or any(not isinstance(p, dict) for p in new.agent_profiles):
                raise ValueError('Некорректный список агентов')
            ids = [p.get('id') for p in new.agent_profiles]
            if any(i not in saved_profiles for i in ids):
                raise ValueError('Создайте агента кнопкой «Добавить агента»')
            if len(set(ids)) != len(ids) or set(ids) != set(saved_profiles):
                raise ValueError('Список агентов изменился. Обновите окно настроек и повторите сохранение')
            def folder(value, label):
                # An empty field must not silently resolve to the program folder.
                if not isinstance(value, str) or not value.strip(): raise ValueError(f'{label}: задайте рабочую папку')
                return str(Path(value.strip()).expanduser().resolve())
            new.workspace = folder(new.workspace, 'Агент 1')
            new.agent_profiles = [dict({key: p[key] for key in PROFILE_KEYS if key in p}, token=saved_profiles[p['id']]['token'],
                                       workspace=folder(p.get('workspace'), f'Агент {number}'))
                                  for number, p in enumerate(new.agent_profiles, 2)]
            # Validate ports/profiles before creating a requested workspace.
            replace(new, setup_complete=False).validate()
            Path(new.workspace).mkdir(parents=True, exist_ok=True)
            for profile in new.agent_profiles:
                Path(profile['workspace']).mkdir(parents=True, exist_ok=True)
            new.validate(); save_config(new, path); config = new
            return asdict(config)
        if action == 'rotate-token':
            config = replace(config, bearer_token='mcp_sec_' + secrets.token_urlsafe(32))
            save_config(config, path); return asdict(config)
        if action == 'add-profile':
            profile_id = 'agent_' + secrets.token_hex(4)
            used_ports = {int(agent['blender_port']) for agent in config.agents()}
            port = next(n for n in range(9877, 65536) if n not in used_ports)
            profile = dict(id=profile_id, name='Агент ' + str(len(config.agents()) + 1),
                token='mcp_sec_' + secrets.token_urlsafe(32), enabled=True, model='sonnet-5.5',
                workspace=str(Path(config.workspace).with_name(Path(config.workspace).name + '_' + profile_id)),
                access_mode='code', blender_host=config.blender_host, blender_port=port)
            new = replace(config, agent_profiles=[*config.agent_profiles, profile])
            new.validate(); Path(profile['workspace']).mkdir(parents=True, exist_ok=True)
            save_config(new, path); config = new
            return asdict(config)
        if action == 'rotate-profile-token':
            new_profiles = [dict(p, token='mcp_sec_' + secrets.token_urlsafe(32)) if p['id'] == payload['id'] else p for p in config.agent_profiles]
            config = replace(config, agent_profiles=new_profiles)
            save_config(config, path); return asdict(config)
        if action == 'state':
            try: state = json.loads((directory / 'runtime.json').read_text(encoding='utf-8'))
            except (OSError, ValueError): state = {}
            from usage_stats import summary, union_seconds
            usage = [dict(summary(db, state.get('pid', 0)), profile_id=p['id'], name=p['name'],
                          model=p['model'], enabled=p.get('enabled', True)) for p, db in stores()]
            total = {key: sum(u[key] for u in usage) for key in
                     ('requests', 'errors', 'input_tokens', 'output_tokens', 'active_calls')}
            intervals = []
            for _, db in stores():
                with db.connect() as connection:
                    intervals.extend((r['started'], r['finished'] if r['finished'] is not None else
                        __import__('time').time() if r['pid'] == state.get('pid') and state.get('status') == 'online' else r['started'])
                        for r in connection.execute('SELECT started,finished,pid FROM usage_calls'))
            total['busy_seconds'] = union_seconds(intervals)
            return {'runtime': state, 'toolCount': len(get_active_tools(config.access_mode, config.enabled_groups, config.disabled_tools)),
                    'usage': dict(total=total, profiles=usage),
                    'browserInstalled': any((directory / 'browsers').glob('chromium*/**/chrome*.exe')),
                    'activity': sorted(records('task', 6) + records('job', 6),
                                       key=lambda r: r['updated_at'], reverse=True)[:6]}
        if action == 'records':
            kind = payload.get('kind', 'task')
            if kind not in ('task', 'job', 'checkpoint', 'operation'): raise ValueError('Неизвестный вид истории')
            return records(kind)
        if action == 'gallery':
            return [dict(record, thumbnail=image(record, 480)) for record in records('artifact', 60)]
        if action == 'artifact':
            record = find_record('artifact', payload['id'])
            return dict(record, preview=image(record, 2048))
        if action == 'artifact-path':
            record = find_record('artifact', payload['id']); file = Path(record['path'])
            if not file.is_absolute(): file = directory / 'artifacts' / file
            if not file.is_file(): raise ValueError('Файл артефакта не найден')
            return str(file)
        if action == 'logs':
            try:
                file = directory / 'logs' / 'server.log'
                with file.open('rb') as handle:
                    handle.seek(max(0, file.stat().st_size - 200000))
                    return handle.read().decode('utf-8', errors='replace')
            except OSError: return ''
        if action == 'probe-blender':
            # The settings form may hold unsaved values; check exactly what the user typed for this agent.
            payload = payload if isinstance(payload, dict) else {'id': payload}
            agent = next((a for a in config.agents() if a['id'] == payload.get('id', 'default')), config.agents()[0])
            host = str(payload.get('host') or agent['blender_host']).strip()
            try: port = int(payload.get('port') or agent['blender_port'])
            except (TypeError, ValueError): raise ValueError('Порт Blender: введите число') from None
            if not 1 <= port <= 65535: raise ValueError('Порт Blender должен быть от 1 до 65535')
            try:
                with socket.create_connection((host, port), timeout=2): pass
            except OSError:
                raise ValueError(f'Blender MCP не отвечает на {host}:{port}. Запустите Blender с аддоном и проверьте порт.') from None
            return {'message': f'Порт {host}:{port} доступен. Проверку аддона выполняет get_blender_status.'}
        if action == 'install-blender-fix':
            from blender_bridge_installer import install_fix
            return install_fix()
        raise ValueError('Неизвестное действие')

    for line in sys.stdin:
        request = {}
        try:
            request = json.loads(line)
            result = {'id': request['id'], 'ok': True, 'data': dispatch(request['action'], request.get('payload', {}))}
        except Exception as error:
            message = str(error)
            for value in (config.bearer_token, config.ngrok_token, *(p['token'] for p in config.agent_profiles)):
                if value: message = message.replace(value, '[REDACTED]')
            result = {'id': request.get('id'), 'ok': False, 'error': message}
        print(json.dumps(result, ensure_ascii=False, default=str), flush=True)


def main():
    from app import configure_utf8_streams
    configure_utf8_streams()
    if '--bridge' in sys.argv:
        bridge()
    elif '--install-browser' in sys.argv:
        from app_config import data_directory
        os.environ['PLAYWRIGHT_BROWSERS_PATH'] = str(data_directory() / 'browsers')
        from playwright.__main__ import main as install
        sys.argv = [sys.argv[0], 'install', 'chromium']; install()
    else:
        from main import main as serve
        serve([arg for arg in sys.argv[1:] if arg != '--server'])


if __name__ == '__main__': main()
