"""Patch only the transport of installed Blender MCP add-ons; retain one original copy."""
import ast
import os
from pathlib import Path
import zipfile

MARKER = '# AgentBox main-thread transport v1'
PATCH = '''
# AgentBox main-thread transport v1
import importlib.util as _ab_import
from pathlib import Path as _ab_Path
_ab_spec = _ab_import.spec_from_file_location('agentbox_blender_bridge', _ab_Path(__file__).with_name('agentbox_blender_bridge.py'))
_ab_bridge = _ab_import.module_from_spec(_ab_spec)
_ab_spec.loader.exec_module(_ab_bridge)
_ab_bridge.install(BlenderMCPServer)

'''


def install_fix(root=None, backup=None):
    from app_config import data_directory
    root = Path(root or Path(os.environ['APPDATA']) / 'Blender Foundation' / 'Blender')
    helper = Path(__file__).with_name('agentbox_blender_bridge.py')
    candidates = [p for p in root.glob('*/scripts/addons/*.py') if p.name in ('blender_mcp_addon.py', 'addon.py')]
    plans = []
    for file in candidates:
        original = file.read_text(encoding='utf-8-sig')
        if MARKER in original:
            plans.append((file, original, None)); continue
        tree = ast.parse(original)
        if not any(isinstance(n, ast.ClassDef) and n.name == 'BlenderMCPServer' for n in tree.body):
            continue
        register = next((n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'register'), None)
        if not register:
            continue
        lines = original.splitlines(keepends=True)
        updated = ''.join(lines[:register.lineno-1]) + PATCH + ''.join(lines[register.lineno-1:])
        ast.parse(updated)
        plans.append((file, updated, original))
    if not plans:
        raise ValueError('Аддон Blender MCP не найден. Установите его в Blender и повторите.')
    backup = Path(backup or data_directory() / 'blender-addon-backup.zip')
    backup.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(backup, 'a', zipfile.ZIP_DEFLATED) as archive:
        saved = set(archive.namelist())
        for file, _updated, original in plans:
            name = 'blender-addons/' + file.relative_to(root).as_posix()
            if original is not None and name not in saved:
                archive.writestr(name, original)
    for file, updated, _original in plans:
        temporary = file.with_suffix('.agentbox.tmp')
        temporary.write_text(updated, encoding='utf-8')
        (file.parent / helper.name).write_bytes(helper.read_bytes())
        temporary.replace(file)
    return {'message': 'Защита аддона установлена. Перезапустите Blender и включите MCP Server.',
            'updated_addons': len(plans)}


if __name__ == '__main__':
    import argparse, json
    import sys
    sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(); parser.add_argument('--backup', type=Path)
    args = parser.parse_args()
    print(json.dumps(install_fix(backup=args.backup), ensure_ascii=False))
