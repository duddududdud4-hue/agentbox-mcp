"""Reliable Blender task operations, context, capture, validation and checkpoints."""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Literal

from PIL import Image as PILImage, ImageDraw
import blender_tools as legacy
import runtime
from artifact_tools import image_content, register_file, save_image
from state_store import ToolFailure

MARKER = "__AGENTBOX_JSON__"
AUTO_CHECKPOINTS_KEPT = 20
MAX_SHOWN_IMAGES = 8


def run_script(code: str, timeout: int | None = None) -> str:
    try:
        return legacy._client.execute_code(code, timeout=timeout or runtime.config().blender_timeout)
    except legacy.BlenderNotRunningError as error:
        # Nothing accepted the connection, so the command cannot be running.
        raise ToolFailure("blender_not_running", str(error), True, operation_may_still_be_running=False,
                          advice="Вызовите launch_blender (можно с blend_file) и повторите команду") from error
    except legacy.BlenderConnectionError as error:
        raise ToolFailure("blender_unavailable_or_timeout", str(error), False,
                          operation_may_still_be_running=True,
                          advice="Проверьте состояние Blender/операции перед повторным выполнением") from error


def viewport_safety_script():
    if not runtime.config().blender_safe_viewport:
        return ''
    return f"""
import bpy
_ab_scene = bpy.context.scene
_ab_scene.render.use_simplify = True
_ab_scene.render.simplify_subdivision = {int(runtime.config().blender_viewport_subdivision)}
for _ab_window in bpy.context.window_manager.windows:
    for _ab_area in _ab_window.screen.areas:
        if _ab_area.type == 'VIEW_3D':
            _ab_area.spaces.active.shading.type = 'SOLID'
"""


def run_json(code: str, timeout: int | None = None) -> dict:
    output = run_script(code, timeout) if timeout is not None else run_script(code)
    if MARKER not in output:
        raise ToolFailure("addon_response_invalid", "Аддон не вернул ожидаемый JSON", output=output[-2000:])
    try:
        return json.loads(output.rsplit(MARKER, 1)[1].splitlines()[0])
    except (ValueError, IndexError) as error:
        raise ToolFailure("addon_response_invalid", "Некорректный JSON от аддона", output=output[-2000:]) from error


SAMPLING_SCRIPT = """
def _ab_render_sample_setting(scene):
    if scene.render.engine == 'CYCLES' and hasattr(scene, 'cycles'):
        return scene.cycles, 'samples', 'cycles.samples'
    if scene.render.engine.startswith('BLENDER_EEVEE') and hasattr(scene, 'eevee') and hasattr(scene.eevee, 'taa_render_samples'):
        return scene.eevee, 'taa_render_samples', 'eevee.taa_render_samples'
    return None, None, None
"""


# One definition of the scene fingerprint for get_blender_context and execute_blender_code,
# so a revision read by one tool can be compared with the other.
SCENE_LIBRARY = SAMPLING_SCRIPT + """
import bpy, json, hashlib, os as _ab_os


def _ab_collect_objects(scene):
    objects = []
    for obj in scene.objects:
        mesh = obj.data if obj.type == 'MESH' else None
        objects.append({
            'name': obj.name, 'type': obj.type,
            'agent_id': obj.get('_agentbox_id', ''),
            'dimensions': [round(float(v), 6) for v in obj.dimensions],
            'location': [round(float(v), 6) for v in obj.location],
            'rotation': [round(float(v), 6) for v in obj.rotation_euler],
            'scale': [round(float(v), 6) for v in obj.scale],
            'visible': not obj.hide_render,
            'collections': [c.name for c in obj.users_collection],
            'materials': [s.material.name if s.material else None for s in obj.material_slots],
            'vertices': len(mesh.vertices) if mesh else 0,
            'polygons': len(mesh.polygons) if mesh else 0,
            'uv_layers': [l.name for l in mesh.uv_layers] if mesh else [],
            'modifiers': [{'name': m.name, 'type': m.type} for m in obj.modifiers],
        })
    objects.sort(key=lambda item: item['name'])
    return objects


def _ab_fingerprint(scene, objects):
    fingerprint = {
        'file': bpy.data.filepath, 'scene': scene.name, 'objects': objects,
        'camera': scene.camera.name if scene.camera else None, 'engine': scene.render.engine,
        'resolution': [scene.render.resolution_x, scene.render.resolution_y, scene.render.resolution_percentage],
        'revision': scene.get('_agentbox_revision', 0),
    }
    return hashlib.sha256(json.dumps(fingerprint, sort_keys=True).encode()).hexdigest(), fingerprint


def _ab_context(scene, objects, revision, fingerprint, object_limit=100000):
    _ab_sample_owner, _ab_sample_attr, _ab_sample_path = _ab_render_sample_setting(scene)
    materials = [{'name': m.name, 'uses_nodes': m.use_nodes,
                  'node_types': sorted(set(n.type for n in m.node_tree.nodes)) if m.node_tree else []}
                 for m in bpy.data.materials]
    active = bpy.context.view_layer.objects.active
    return {
        'blender_version': bpy.app.version_string, 'file': bpy.data.filepath, 'scene': scene.name,
        'mode': bpy.context.mode, 'active_object': active.name if active else None,
        'selected_objects': [o.name for o in bpy.context.selected_objects],
        'units': {'system': scene.unit_settings.system, 'scale_length': scene.unit_settings.scale_length},
        'scene_revision': revision, 'object_count': len(objects), 'objects': objects[:object_limit],
        'collections': [c.name for c in bpy.data.collections], 'materials': materials,
        'camera': scene.camera.name if scene.camera else None,
        'lights': [o.name for o in scene.objects if o.type == 'LIGHT'],
        'render': {'engine': scene.render.engine, 'resolution': fingerprint['resolution'],
                   'frame': scene.frame_current, 'filepath': scene.render.filepath,
                   'samples': getattr(_ab_sample_owner, _ab_sample_attr) if _ab_sample_owner else None,
                   'samples_property': _ab_sample_path,
                   'available_engines': [e.identifier for e in scene.render.bl_rna.properties['engine'].enum_items]},
        'missing_textures': [i.filepath for i in bpy.data.images if i.source == 'FILE' and not i.packed_file
                             and i.filepath and not _ab_os.path.exists(bpy.path.abspath(i.filepath))],
        'capabilities': {'viewport': any(a.type == 'VIEW_3D' for a in bpy.context.screen.areas) if bpy.context.screen else False,
                         'render': True, 'background': bpy.app.background},
    }
"""

CONTEXT_SCRIPT = SCENE_LIBRARY + """
_ab_scene = bpy.context.scene
_ab_objects = _ab_collect_objects(_ab_scene)
_ab_revision, _ab_fp = _ab_fingerprint(_ab_scene, _ab_objects)
print('__AGENTBOX_JSON__' + json.dumps(_ab_context(_ab_scene, _ab_objects, _ab_revision, _ab_fp), ensure_ascii=False))
"""


def _snapshot() -> dict:
    return run_json(CONTEXT_SCRIPT)


def get_blender_context(object_filter: str = "", limit: int = 100, include_materials: bool = True,
                        task_id: str = "") -> dict:
    """Inspect Blender version, file, mode, units, collections, objects, dimensions,
    materials, camera, lights and render settings. Read before editing. scene_revision is
    a state fingerprint (not a full hash of every mesh vertex). Request object details as needed."""
    snapshot = _snapshot()
    objects = snapshot["objects"]
    if object_filter:
        objects = [o for o in objects if object_filter.lower() in o["name"].lower()]
    snapshot["matched_object_count"] = len(objects)
    snapshot["objects"] = objects[:max(1, min(limit, 1000))]
    snapshot["truncated"] = len(objects) > len(snapshot["objects"])
    if not include_materials:
        snapshot.pop("materials", None)
    if task_id:
        task = runtime.store().get("task", task_id)
        snapshot["task_brief"] = task["brief"]
        snapshot["task_requirements"] = task["requirements"]
    return snapshot


def create_checkpoint(name: str = "checkpoint", task_id: str = "") -> dict:
    """Save a persistent .blend checkpoint with a unique ID, exact name, task and scene identity.
    Use returned checkpoint_id when restoring; checkpoints are ordered by creation time."""
    if task_id:
        runtime.store().get("task", task_id)
    checkpoint_id = uuid.uuid4().hex
    path = runtime.store().directory / "checkpoints" / (checkpoint_id + ".blend")
    path.parent.mkdir(exist_ok=True)
    # Scene identity and the copy are taken in one round trip.
    observed = run_json(SCENE_LIBRARY + f"""
_ab_scene = bpy.context.scene
_ab_revision, _ = _ab_fingerprint(_ab_scene, _ab_collect_objects(_ab_scene))
bpy.ops.wm.save_as_mainfile(filepath={str(path)!r}, copy=True)
print('{MARKER}' + json.dumps({{'file': bpy.data.filepath, 'scene': _ab_scene.name, 'scene_revision': _ab_revision}}))
""")
    return _register_checkpoint(checkpoint_id, path, name, task_id, observed)


def _register_checkpoint(checkpoint_id: str, path: Path, name: str, task_id: str, observed: dict,
                         automatic: bool = False) -> dict:
    if not path.is_file():
        raise ToolFailure("checkpoint_missing", "Blender не создал файл контрольной точки")
    record = runtime.store().put("checkpoint", {
        "name": name, "path": str(path), "source_file": observed.get("file", ""),
        "scene": observed.get("scene", ""), "scene_revision": observed.get("scene_revision", ""),
        "bytes": path.stat().st_size, "automatic": automatic,
    }, checkpoint_id, task_id)
    if automatic:
        _prune_automatic_checkpoints()
    return dict(record, checkpoint_id=checkpoint_id)


def _prune_automatic_checkpoints():
    """Keep only the newest automatic copies. Explicit checkpoints and older records stay."""
    folder = (runtime.store().directory / "checkpoints").resolve()
    automatic = [r for r in runtime.store().list("checkpoint", limit=500) if r.get("automatic")]
    for record in automatic[AUTO_CHECKPOINTS_KEPT:]:
        path = Path(record["path"]).resolve()
        if path.parent == folder:
            path.unlink(missing_ok=True)
        runtime.store().delete("checkpoint", record["id"])


def list_checkpoints(task_id: str = "", limit: int = 50) -> dict:
    """List persistent Blender checkpoints newest first; includes IDs and source scene."""
    return {"checkpoints": runtime.store().list("checkpoint", task_id, limit)}


def restore_checkpoint(name: str = "", checkpoint_id: str = "", task_id: str = "") -> dict:
    """Restore an exact checkpoint ID/name. A missing or ambiguous name is an error.
    Empty ID/name selects the newest checkpoint of the specified task (task ID is required)."""
    if checkpoint_id:
        record = runtime.store().get("checkpoint", checkpoint_id)
        if task_id and record["task_id"] != task_id:
            raise ToolFailure("checkpoint_task_mismatch", "Контрольная точка принадлежит другой задаче")
    else:
        if not name and not task_id:
            raise ToolFailure("checkpoint_required", "Укажите checkpoint_id, точное имя или task_id")
        records = runtime.store().list("checkpoint", task_id, 500)
        matching = [r for r in records if r["name"] == name] if name else records
        if not matching:
            raise ToolFailure("checkpoint_not_found", "Указанная контрольная точка не найдена")
        if name and len(matching) > 1:
            raise ToolFailure("checkpoint_ambiguous", "Имя не уникально; используйте checkpoint_id")
        record = matching[0]
    path = Path(record["path"]).resolve()
    path.relative_to((runtime.store().directory / "checkpoints").resolve())
    if not path.is_file():
        raise ToolFailure("checkpoint_missing", "Файл контрольной точки отсутствует")
    run_script(f"import bpy\nbpy.ops.wm.open_mainfile(filepath={str(path)!r})\n")
    return {"restored": record["id"], "name": record["name"], "context": get_blender_context()}


def get_operation_status(operation_id: str) -> dict:
    """Inspect a persistent operation before repeating a command after timeout or disconnect."""
    return runtime.store().get("operation", operation_id)


# Runs inside Blender in one round trip: precondition, optional checkpoint, the agent's code,
# created/deleted objects, task collection, scene revision and optional context.
OPERATION_SCRIPT = SCENE_LIBRARY + r"""
import linecache as _ab_linecache, sys as _ab_sys, time as _ab_time, traceback as _ab_traceback
from contextlib import redirect_stderr as _ab_redirect_stderr
_ab_p = json.loads(__AB_PARAMS__)
_ab_t0 = _ab_time.perf_counter()
_ab_scene = bpy.context.scene
_ab_r = {'error': None, 'error_phase': None, 'created_objects': [], 'deleted_objects': [],
         'images': [], 'checkpoint_saved': False, 'file': bpy.data.filepath, 'scene': _ab_scene.name}


def _ab_key(obj):
    return obj.session_uid if hasattr(obj, 'session_uid') else (obj.as_pointer(), obj.name)


def _ab_format_error(error):
    frames = _ab_traceback.extract_tb(error.__traceback__)
    # Drop the AgentBox wrapper frames; keep the agent's code and everything it called.
    while frames and frames[0].filename == '<string>':
        frames = frames[1:]
    skipped = max(0, len(frames) - 30)
    lines = ['Traceback (most recent call last):\n']
    if skipped:
        lines.append(f'  ... {skipped} frames skipped ...\n')
    lines += _ab_traceback.format_list(frames[skipped:])
    lines += _ab_traceback.format_exception_only(type(error), error)
    return ''.join(lines)


def ab_show(path, label=''):
    '''Return this image file to the agent in the same response (render, playblast frame, sheet).'''
    _ab_r['images'].append({'path': _ab_os.path.abspath(bpy.path.abspath(str(path))), 'label': str(label)})
    return path


_ab_objects = _ab_collect_objects(_ab_scene)
_ab_before_revision, _ = _ab_fingerprint(_ab_scene, _ab_objects)
_ab_r['scene_revision_before'] = _ab_before_revision
if _ab_p['expected'] and _ab_p['expected'] != _ab_before_revision:
    _ab_r.update(error='Сцена изменилась после чтения: ожидалась scene_revision ' + _ab_p['expected'][:16]
                 + '…, сейчас ' + _ab_before_revision[:16] + '…. Код не выполнялся.', error_phase='precondition')
elif _ab_p['checkpoint_path']:
    try:
        bpy.ops.wm.save_as_mainfile(filepath=_ab_p['checkpoint_path'], copy=True)
        _ab_r['checkpoint_saved'] = True
    except Exception:
        _ab_r.update(error=_ab_traceback.format_exc(), error_phase='checkpoint')

if _ab_r['error'] is None:
    _ab_before = {_ab_key(o): o.name for o in bpy.data.objects}
    _ab_spaces = bpy.app.driver_namespace.setdefault('agentbox_namespaces', {})
    if _ab_p['namespace']:
        _ab_ns = _ab_spaces.setdefault(_ab_p['namespace'], {})
    else:
        _ab_ns = {}
    _ab_ns.update(bpy=bpy, ab_show=ab_show, ARGS=_ab_p['args'], __name__='__main__')
    _ab_ns.pop('__file__', None)
    _ab_saved_argv, _ab_added_path, _ab_dont_write = list(_ab_sys.argv), None, None
    try:
        _ab_linecache.cache[_ab_p['filename']] = (len(_ab_p['source']), None,
                                                  _ab_p['source'].splitlines(True), _ab_p['filename'])
        if _ab_p['script']:
            _ab_ns['__file__'] = _ab_p['filename']
            _ab_folder = _ab_os.path.dirname(_ab_p['filename'])
            _ab_protected = tuple(_ab_os.path.normcase(_ab_os.path.abspath(p)) for p in bpy.utils.script_paths())
            if _ab_p['reload_modules'] and not _ab_os.path.normcase(_ab_folder).startswith(_ab_protected):
                # Sibling modules edited since the last run must be imported again. Their .pyc is
                # dropped too: an edit within the same second and size passes the mtime check.
                _ab_dont_write, _ab_sys.dont_write_bytecode = _ab_sys.dont_write_bytecode, True
                for _ab_name, _ab_module in list(_ab_sys.modules.items()):
                    _ab_module_file = getattr(_ab_module, '__file__', None) or ''
                    if _ab_module_file and _ab_os.path.normcase(_ab_os.path.abspath(_ab_module_file)).startswith(
                            _ab_os.path.normcase(_ab_folder) + _ab_os.sep):
                        _ab_sys.modules.pop(_ab_name, None)
                        _ab_cached = getattr(_ab_module, '__cached__', None) or ''
                        if _ab_cached.endswith('.pyc') and '__pycache__' in _ab_cached:
                            try:
                                _ab_os.remove(_ab_cached)
                            except OSError:
                                pass
            if _ab_folder not in _ab_sys.path:
                _ab_sys.path.insert(0, _ab_folder)
                _ab_added_path = _ab_folder
            _ab_sys.argv = [_ab_p['filename'], *(str(a) for a in _ab_p['args'])] if isinstance(_ab_p['args'], list) else [_ab_p['filename']]
        with _ab_redirect_stderr(_ab_sys.stdout):
            exec(compile(_ab_p['source'], _ab_p['filename'], 'exec'), _ab_ns)
    except BaseException as _ab_exception:
        if isinstance(_ab_exception, KeyboardInterrupt):
            raise
        # sys.exit()/sys.exit(0) in a script is a normal end, not an error.
        if not (isinstance(_ab_exception, SystemExit) and _ab_exception.code in (None, 0)):
            _ab_r.update(error=_ab_format_error(_ab_exception), error_phase='user_code')
    finally:
        _ab_sys.argv = _ab_saved_argv
        if _ab_dont_write is not None:
            _ab_sys.dont_write_bytecode = _ab_dont_write
        if _ab_added_path and _ab_added_path in _ab_sys.path:
            _ab_sys.path.remove(_ab_added_path)
    try:
        # User code may delete collections or load another file: reacquire everything by name.
        _ab_scene = bpy.context.scene
        _ab_after = {_ab_key(o): o for o in bpy.data.objects}
        _ab_created = [o for key, o in _ab_after.items() if key not in _ab_before]
        _ab_r['created_objects'] = sorted(o.name for o in _ab_created)
        _ab_r['deleted_objects'] = sorted(name for key, name in _ab_before.items() if key not in _ab_after)
        if _ab_created and _ab_p['task_id']:
            _ab_collection_name = 'AgentBox_' + _ab_p['task_id'][:12]
            _ab_collection = bpy.data.collections.get(_ab_collection_name)
            if _ab_collection is None:
                _ab_collection = bpy.data.collections.new(_ab_collection_name)
                _ab_scene.collection.children.link(_ab_collection)
            for _ab_obj in _ab_created:
                _ab_obj['_agentbox_task'] = _ab_p['task_id']
                _ab_obj['_agentbox_operation'] = _ab_p['operation_id']
                if _ab_obj.name not in _ab_collection.objects:
                    _ab_collection.objects.link(_ab_obj)
            _ab_r['collection'] = _ab_collection_name
        # Older AgentBox versions created an empty collection on every call.
        _ab_empty = [c for c in bpy.data.collections if c.name.startswith('AgentBox_') and c.library is None
                     and not c.objects and not c.children]
        for _ab_c in _ab_empty:
            bpy.data.collections.remove(_ab_c)
        _ab_r['removed_empty_collections'] = len(_ab_empty)
        if bpy.context.view_layer:
            bpy.context.view_layer.update()
        _ab_objects = _ab_collect_objects(_ab_scene)
        _ab_changed = _ab_fingerprint(_ab_scene, _ab_objects)[0] != _ab_before_revision or bool(
            _ab_r['created_objects'] or _ab_r['deleted_objects'])
        _ab_r['scene_changed'] = _ab_changed
        _ab_r['read_only_violated'] = bool(_ab_p['read_only'] and _ab_changed)
        # The fingerprint is not a hash of every vertex: any code that may write bumps the revision.
        if not _ab_p['read_only'] or _ab_changed:
            _ab_scene['_agentbox_revision'] = _ab_scene.get('_agentbox_revision', 0) + 1
    except Exception:
        _ab_r['error'] = (_ab_r['error'] or '') + '\nAgentBox bookkeeping:\n' + _ab_traceback.format_exc()
        _ab_r['error_phase'] = _ab_r['error_phase'] or 'bookkeeping'

try:
    _ab_scene = bpy.context.scene
    _ab_objects = _ab_collect_objects(_ab_scene)
    _ab_revision, _ab_fp = _ab_fingerprint(_ab_scene, _ab_objects)
    _ab_r['scene_revision'] = _ab_revision
    if _ab_p['inspect_after']:
        _ab_r['context'] = _ab_context(_ab_scene, _ab_objects, _ab_revision, _ab_fp, 100)
except Exception:
    _ab_r['observation_error'] = _ab_traceback.format_exc()[-2000:]
_ab_r['seconds'] = round(_ab_time.perf_counter() - _ab_t0, 3)
print(__AB_MARKER__ + json.dumps(_ab_r, ensure_ascii=False, default=str))
"""


def _shorten(text: str, limit: int) -> str:
    """Keep the start and the (usually more useful) end of a long output."""
    if len(text) <= limit:
        return text
    head = max(200, limit // 4)
    tail = max(200, limit - head)
    return text[:head] + f"\n…[пропущено {len(text) - head - tail} символов]…\n" + text[-tail:]


def _shown_images(paths: list, task_id: str, operation_id: str) -> tuple[list, list]:
    """Register image files named by show_images/ab_show and return them with the result."""
    records, content, seen = [], [], set()
    for item in paths:
        path = Path(item["path"] if isinstance(item, dict) else item)
        label = item.get("label", "") if isinstance(item, dict) else ""
        key = os.path.normcase(str(path))
        if key in seen:
            continue
        seen.add(key)
        if len(records) >= MAX_SHOWN_IMAGES:
            records.append({"path": str(path), "error": f"показано не больше {MAX_SHOWN_IMAGES} изображений"})
            continue
        try:
            with PILImage.open(path) as probe:
                width, height = probe.size
            artifact_id = uuid.uuid4().hex
            target = runtime.artifact_directory() / (artifact_id + (path.suffix.lower() or ".png"))
            shutil.copy2(path, target)
            record = register_file(target, "blender_output", task_id, {
                "source_path": str(path), "label": label, "operation_id": operation_id,
                "width": width, "height": height}, artifact_id)
            records.append({"artifact_id": record["id"], "path": str(path), "label": label,
                            "width": width, "height": height})
            content += image_content(target)[1:]
        except (OSError, ValueError) as error:
            records.append({"path": str(path), "error": f"не удалось открыть изображение: {error}"})
    return records, content


def _run_operation(source: str, filename: str, *, script: bool, operation_id: str, task_id: str,
                   expected_scene_revision: str, checkpoint: bool, inspect_after: bool, read_only: bool,
                   namespace: str, args, show_images: list[str] | None, reload_modules: bool,
                   max_output_chars: int, identity: str):
    if task_id:
        runtime.store().get("task", task_id)
    if namespace and (len(namespace) > 64 or not namespace.replace('_', '').replace('-', '').isalnum()):
        raise ToolFailure("invalid_namespace", "namespace: до 64 букв, цифр, '_' или '-'")
    if args is not None and not isinstance(args, (list, dict)):
        raise ToolFailure("invalid_arguments", "args: список или словарь")
    operation_id = operation_id or uuid.uuid4().hex
    code_hash = hashlib.sha256(identity.encode()).hexdigest()
    max_output_chars = max(500, min(int(max_output_chars or 8000), 100000))
    with runtime.endpoint_lock():
        for old in runtime.store().list('operation', task_id, 100, order_updated=True):
            if old['id'] != operation_id and old.get('code_hash') == code_hash and old.get('status') in ('running', 'unknown'):
                raise ToolFailure('operation_not_repeatable', 'Такой код уже отправлен в Blender и ещё не подтверждён; проверьте get_operation_status',
                                  operation_id=old['id'], status=old['status'])
        try:
            previous = runtime.store().get("operation", operation_id)
        except ToolFailure:
            previous = None
        if previous and previous["status"] != "not_started":
            if previous["code_hash"] != code_hash or previous["task_id"] != task_id:
                raise ToolFailure("operation_conflict", "Этот operation_id использован для другой команды/задачи")
            if previous["status"] == "complete":
                return dict(previous["result"], reused=True)
            raise ToolFailure("operation_not_repeatable", "Операция уже запускалась; проверьте статус, не повторяйте её автоматически",
                              operation_id=operation_id, status=previous["status"])
        automatic = not checkpoint and runtime.config().auto_checkpoint and not read_only
        checkpoint_id = uuid.uuid4().hex if (checkpoint or automatic) else ""
        checkpoint_path = runtime.store().directory / "checkpoints" / (checkpoint_id + ".blend") if checkpoint_id else None
        if checkpoint_path:
            checkpoint_path.parent.mkdir(exist_ok=True)
        params = {"source": source, "filename": filename, "script": script, "args": args if args is not None else [],
                  "namespace": namespace, "expected": expected_scene_revision, "read_only": read_only,
                  "checkpoint_path": str(checkpoint_path) if checkpoint_path else "", "task_id": task_id,
                  "operation_id": operation_id, "inspect_after": inspect_after, "reload_modules": reload_modules}
        marker = "__AGENTBOX_OPERATION_" + uuid.uuid4().hex + "__"
        # The marker goes in first: the parameters carry the agent's code verbatim.
        wrapped = (viewport_safety_script() + OPERATION_SCRIPT
                   .replace("__AB_MARKER__", repr(marker))
                   .replace("__AB_PARAMS__", repr(json.dumps(params, ensure_ascii=False))))
        record = runtime.store().put("operation", {"code_hash": code_hash, "status": "running",
                                                   "kind": "blender_script" if script else "blender_code",
                                                   "script_path": filename if script else ""}, operation_id, task_id)
        began, output = time.monotonic(), ""
        try:
            output = run_script(wrapped)
            if marker not in output:
                raise ValueError("no result marker")
            printed, payload = output.rsplit(marker, 1)
            outcome = json.loads(payload.splitlines()[0])
        except ToolFailure as error:
            not_started = error.code == "blender_not_running"
            checkpoint_record = None
            if checkpoint_path and checkpoint_path.is_file():
                checkpoint_record = _register_checkpoint(checkpoint_id, checkpoint_path, "before_" + operation_id[:48],
                                                         task_id, {}, automatic)
            details = dict(error.details, operation_id=operation_id,
                           checkpoint_id=checkpoint_record["id"] if checkpoint_record else "",
                           changes_may_have_been_applied=not not_started,
                           changes_partially_applied=False if not_started else None)
            runtime.store().put("operation", dict(record, status="not_started" if not_started else "unknown",
                                error=str(error), failure_details=details), operation_id, task_id)
            raise ToolFailure(error.code, str(error), error.retryable, **details) from error
        except Exception as error:
            # The add-on answered with an error or an unreadable result: the script may have run.
            details = {"operation_id": operation_id, "changes_may_have_been_applied": True,
                       "changes_partially_applied": None, "output": _shorten(output or "", 2000)}
            runtime.store().put("operation", dict(record, status="failed", error=str(error)[-4000:],
                                failure_details=details), operation_id, task_id)
            raise ToolFailure("addon_response_invalid", f"Аддон Blender вернул ошибку или неполный ответ: {_shorten(str(error), 4000)}",
                              False, **details) from error
        checkpoint_record = None
        if outcome.get("checkpoint_saved"):
            checkpoint_record = _register_checkpoint(checkpoint_id, checkpoint_path, "before_" + operation_id[:48],
                                                     task_id, {"file": outcome.get("file", ""), "scene": outcome.get("scene", ""),
                                                               "scene_revision": outcome.get("scene_revision_before", "")}, automatic)
        # scene_changed: objects/settings in the fingerprint differ, or objects were added/removed.
        # scene_revision also advances after any call without read_only (vertex edits are not hashed).
        changed = bool(outcome.get("scene_changed", outcome.get("scene_revision") != outcome.get("scene_revision_before")))
        common = {"operation_id": operation_id, "scene_revision": outcome.get("scene_revision", ""),
                  "scene_revision_before": outcome.get("scene_revision_before", ""), "scene_changed": changed,
                  "created_objects": outcome.get("created_objects", []),
                  "checkpoint_id": checkpoint_record["id"] if checkpoint_record else "",
                  "blender_seconds": outcome.get("seconds"), "total_seconds": round(time.monotonic() - began, 3)}
        for optional in ("deleted_objects", "collection", "removed_empty_collections", "read_only_violated", "observation_error"):
            if outcome.get(optional):
                common[optional] = outcome[optional]
        if inspect_after and outcome.get("context"):
            common["context"] = outcome["context"]
        if outcome.get("error"):
            phase = outcome.get("error_phase")
            ran = phase in ("user_code", "bookkeeping")
            details = dict(common, error_phase=phase, output=_shorten(printed, min(max_output_chars, 4000)),
                           changes_may_have_been_applied=ran,
                           changes_partially_applied=(True if changed and ran else None) if ran else False,
                           advice='Не повторяйте код автоматически: проверьте created_objects и scene_changed. '
                                  'Откат — restore_checkpoint, если создавалась контрольная точка.')
            runtime.store().put("operation", dict(record, status="failed", error=outcome["error"][-4000:],
                                checkpoint_id=common["checkpoint_id"], failure_details=details), operation_id, task_id)
            code = "scene_changed" if phase == "precondition" else "checkpoint_failed" if phase == "checkpoint" else "blender_execution_failed"
            raise ToolFailure(code, _shorten(outcome["error"].strip(), 6000), False, **details)
        result = dict(common, output=_shorten(printed, max_output_chars), reused=False)
        requested = [{"path": str(__import__("tools").resolve_path(p)), "label": ""} for p in (show_images or [])]
        records, images = _shown_images(requested + outcome.get("images", []), task_id, operation_id) \
            if (requested or outcome.get("images")) else ([], [])
        if records:
            result["images"] = records
        runtime.store().put("operation", dict(record, status="complete", result=result,
                            source_file=outcome.get("file", ""), scene_revision_before=result["scene_revision_before"]),
                            operation_id, task_id)
        if images:
            return [json.dumps(result, ensure_ascii=False)] + images
        return result


def execute_blender_code(code: str, operation_id: str = "", task_id: str = "",
                         expected_scene_revision: str = "", checkpoint: bool = False,
                         inspect_after: bool = False, read_only: bool = False, namespace: str = "",
                         show_images: list[str] | None = None, max_output_chars: int = 8000) -> dict | list:
    """Run Python in Blender in ONE round trip. Returns output, scene_revision, scene_changed,
    created_objects. Errors return the traceback first (line numbers of your code).
    checkpoint=true saves a .blend copy before running (only before risky changes).
    read_only=true for queries: scene_revision stays unchanged unless the scene really changed.
    namespace="name" keeps variables/functions between calls. show_images=[paths] or ab_show(path)
    inside the code return those images in this response. inspect_after=true adds scene context.
    operation_id makes retries safe: a completed ID returns the saved result."""
    return _run_operation(code, "<agentbox-operation>", script=False, operation_id=operation_id, task_id=task_id,
                          expected_scene_revision=expected_scene_revision, checkpoint=checkpoint,
                          inspect_after=inspect_after, read_only=read_only, namespace=namespace, args=None,
                          show_images=show_images, reload_modules=False, max_output_chars=max_output_chars,
                          identity=code)


def run_blender_script(path: str, args: list | dict | None = None, namespace: str = "",
                       operation_id: str = "", task_id: str = "", expected_scene_revision: str = "",
                       checkpoint: bool = False, read_only: bool = False, show_images: list[str] | None = None,
                       reload_modules: bool = True, inspect_after: bool = False,
                       max_output_chars: int = 8000) -> dict | list:
    """Run a .py file in Blender with arguments, like execute_blender_code. Inside the script:
    ARGS (list/dict), sys.argv=[path, *args] for a list, __file__, the script folder on sys.path.
    reload_modules=true re-imports edited sibling modules. Tracebacks show the file's own lines.
    namespace keeps globals between runs; ab_show(path) returns images in this response."""
    target = __import__("tools").resolve_path(path)
    if target.suffix.lower() != ".py" or not target.is_file():
        raise ToolFailure("script_not_found", f"Не найден файл .py: {target}")
    raw = target.read_bytes()
    source = raw.decode("utf-8-sig", errors="replace")
    identity = json.dumps({"path": str(target), "sha256": hashlib.sha256(raw).hexdigest(), "args": args,
                           "namespace": namespace}, sort_keys=True, ensure_ascii=False, default=str)
    return _run_operation(source, str(target), script=True, operation_id=operation_id, task_id=task_id,
                          expected_scene_revision=expected_scene_revision, checkpoint=checkpoint,
                          inspect_after=inspect_after, read_only=read_only, namespace=namespace, args=args,
                          show_images=show_images, reload_modules=reload_modules,
                          max_output_chars=max_output_chars, identity=identity)


def _capture_metadata(snapshot: dict, view: str, kind: str) -> dict:
    return {"view": view, "capture_kind": kind, "source_file": snapshot["file"],
            "scene": snapshot["scene"], "scene_revision": snapshot["scene_revision"]}


def get_viewport_screenshot(max_size: int = 0, view_angle: Literal["current", "front", "top", "right", "iso"] = "current",
                            object_name: str = "", task_id: str = "") -> list:
    """Capture a fresh viewport PNG with scene revision and timestamp. For details, capture an
    object or crop the returned artifact via view_artifact. Restores viewport/render settings on error."""
    size = max_size or runtime.config().image_size
    if not 256 <= size <= 4096:
        raise ToolFailure("invalid_size", "Размер изображения: 256–4096")
    snapshot = _snapshot()
    path = runtime.artifact_directory() / (uuid.uuid4().hex + ".png")
    code = f"""
import bpy
from mathutils import Quaternion
scene = bpy.context.scene
area = next((a for a in bpy.context.screen.areas if a.type == 'VIEW_3D'), None) if bpy.context.screen else None
if not area:
    raise RuntimeError('No 3D viewport: open a Blender window or use render_preview')
region = next(r for r in area.regions if r.type == 'WINDOW')
r3d = area.spaces.active.region_3d
saved_view = (r3d.view_perspective, r3d.view_rotation.copy(), r3d.view_distance, r3d.view_location.copy())
saved_render = (scene.render.filepath, scene.render.image_settings.file_format, scene.render.resolution_x,
                scene.render.resolution_y, scene.render.resolution_percentage)
saved_selected = list(bpy.context.selected_objects)
saved_active = bpy.context.view_layer.objects.active
try:
    scene.render.filepath = {str(path)!r}
    scene.render.image_settings.file_format = 'PNG'
    scene.render.resolution_x, scene.render.resolution_y, scene.render.resolution_percentage = {size}, {int(size * .75)}, 100
    with bpy.context.temp_override(area=area, region=region):
        if {view_angle!r} in ('front', 'top', 'right'):
            bpy.ops.view3d.view_axis(type={view_angle.upper()!r})
        elif {view_angle!r} == 'iso':
            bpy.ops.view3d.view_axis(type='FRONT')
            bpy.ops.view3d.view_orbit(type='ORBITUP', angle=.615)
            bpy.ops.view3d.view_orbit(type='ORBITRIGHT', angle=.785)
        if {object_name!r}:
            obj = bpy.data.objects.get({object_name!r})
            if not obj: raise RuntimeError('Object not found')
            bpy.ops.object.select_all(action='DESELECT')
            obj.select_set(True)
            bpy.context.view_layer.objects.active = obj
            bpy.ops.view3d.view_selected()
        elif {view_angle!r} != 'current':
            bpy.ops.view3d.view_all()
        bpy.ops.render.opengl(write_still=True, view_context=True)
finally:
    r3d.view_perspective, r3d.view_rotation, r3d.view_distance, r3d.view_location = saved_view
    scene.render.filepath, scene.render.image_settings.file_format, scene.render.resolution_x, scene.render.resolution_y, scene.render.resolution_percentage = saved_render
    for obj in bpy.context.selected_objects: obj.select_set(False)
    for obj in saved_selected:
        if obj.name in bpy.data.objects: obj.select_set(True)
    bpy.context.view_layer.objects.active = saved_active
"""
    run_script(code)
    if not path.is_file():
        raise ToolFailure("capture_missing", "Blender не создал новый снимок")
    record = register_file(path, "viewport", task_id, _capture_metadata(snapshot, view_angle, "viewport"))
    return [json.dumps(record, ensure_ascii=False)] + image_content(path, size)


def get_multiview_screenshot(max_size: int = 0, task_id: str = "", object_name: str = "") -> list:
    """Capture top/front/right/isometric views with labels. Use separate full-size views
    or view_artifact crops for fine details; all captures preserve viewport settings."""
    size = max_size or runtime.config().image_size
    tiles = []
    artifact_ids = []
    for view in ("top", "iso", "front", "right"):
        result = get_viewport_screenshot(max(256, min(size, 4096)), view, object_name, task_id)
        record = json.loads(result[0])
        artifact_ids.append(record["id"])
        with PILImage.open(record["path"]) as im:
            tiles.append(im.convert("RGB"))
    cell = max(256, min(size // 2, 2048))
    sheet = PILImage.new("RGB", (cell * 2, (int(cell * .75) + 34) * 2), "#111827")
    draw = ImageDraw.Draw(sheet)
    for index, (label, tile) in enumerate(zip(("TOP", "ISOMETRIC", "FRONT", "RIGHT"), tiles)):
        x, y = (index % 2) * cell, (index // 2) * (int(cell * .75) + 34)
        tile.thumbnail((cell, int(cell * .75)))
        sheet.paste(tile, (x, y + 34))
        draw.text((x + 12, y + 9), label, fill="#ffffff")
    record = save_image(sheet, "multiview", task_id, {"view": "top/iso/front/right",
                        "individual_artifact_ids": artifact_ids, "capture_kind": "viewport"})
    return [json.dumps(record, ensure_ascii=False)] + image_content(Path(record["path"]), max(512, size))


def render_preview(task_id: str = "", quality: Literal["draft", "final"] = "draft",
                   camera_name: str = "", max_size: int = 0,
                   engine: Literal["current", "CYCLES", "BLENDER_EEVEE_NEXT", "BLENDER_EEVEE"] = "current",
                   samples: int = 0) -> list:
    """Render the scene through its camera, distinct from a viewport screenshot.
    max_size is the longest rendered side in pixels, also in draft. Draft lowers
    sample count only. Uses the active engine's samples, restores settings afterward.
    For long renders call start_job(tool_name='render_preview', arguments=...)."""
    snapshot = _snapshot()
    if not camera_name and not snapshot["camera"]:
        raise ToolFailure("camera_required", "Назначьте камеру сцены")
    size = max_size or runtime.config().image_size
    if not 256 <= size <= 4096 or not 0 <= samples <= 4096:
        raise ToolFailure("invalid_render_settings", "Размер: 256–4096; samples: 0–4096")
    path = runtime.artifact_directory() / (uuid.uuid4().hex + ".png")
    code = SAMPLING_SCRIPT + f"""
import bpy
scene = bpy.context.scene
saved = (scene.render.filepath, scene.render.image_settings.file_format, scene.render.resolution_x,
         scene.render.resolution_y, scene.render.resolution_percentage, scene.render.engine, scene.camera, scene.render.use_simplify)
_ab_sample_owner = _ab_sample_attr = _ab_saved_samples = None
try:
    if {quality!r} == 'final':
        scene.render.use_simplify = False
    if {camera_name!r}:
        camera = bpy.data.objects.get({camera_name!r})
        if not camera or camera.type != 'CAMERA': raise RuntimeError('Camera not found')
        scene.camera = camera
    if {engine!r} != 'current':
        requested = {engine!r}
        available = {{e.identifier for e in scene.render.bl_rna.properties['engine'].enum_items}}
        if requested not in available and requested in ('BLENDER_EEVEE', 'BLENDER_EEVEE_NEXT'):
            requested = next((e for e in ('BLENDER_EEVEE', 'BLENDER_EEVEE_NEXT') if e in available), requested)
        scene.render.engine = requested
    ratio = scene.render.resolution_y / max(1, scene.render.resolution_x)
    scene.render.resolution_x = max(1, int({size} / max(1, ratio)))
    scene.render.resolution_y = max(1, int({size} * min(1, ratio)))
    scene.render.resolution_percentage = 100
    _ab_sample_owner, _ab_sample_attr, _ab_sample_path = _ab_render_sample_setting(scene)
    if _ab_sample_owner:
        _ab_saved_samples = getattr(_ab_sample_owner, _ab_sample_attr)
        setattr(_ab_sample_owner, _ab_sample_attr, {samples} or (32 if {quality!r} == 'draft' else _ab_saved_samples))
    _ab_render_settings = {{'engine': scene.render.engine,
        'samples': getattr(_ab_sample_owner, _ab_sample_attr) if _ab_sample_owner else None,
        'samples_property': _ab_sample_path}}
    scene.render.image_settings.file_format = 'PNG'
    scene.render.filepath = {str(path)!r}
    bpy.ops.render.render(write_still=True)
    import json
    print({MARKER!r} + json.dumps(_ab_render_settings))
finally:
    scene.render.filepath, scene.render.image_settings.file_format, scene.render.resolution_x, scene.render.resolution_y, scene.render.resolution_percentage, scene.render.engine, scene.camera, scene.render.use_simplify = saved
    if _ab_saved_samples is not None: setattr(_ab_sample_owner, _ab_sample_attr, _ab_saved_samples)
"""
    rendered = run_json(code, max(runtime.config().blender_timeout, 600))
    if not path.is_file():
        raise ToolFailure("render_missing", "Файл рендера не появился")
    metadata = _capture_metadata(snapshot, camera_name or snapshot["camera"], "render")
    with PILImage.open(path) as image:
        width, height = image.size
    metadata.update(rendered, quality=quality, width=width, height=height, max_size=size)
    record = register_file(path, "render", task_id, metadata)
    return [json.dumps(record, ensure_ascii=False)] + image_content(path, size)


def validate_scene(required_objects: list[str] | None = None, dimensions: dict[str, list[float]] | None = None,
                   required_materials: list[str] | None = None, max_polygons: int = 0,
                   require_camera: bool = True, require_textures: bool = True,
                   tolerance: float = 0.01, manifold_objects: list[str] | None = None) -> dict:
    """Check measurable criteria: exact object/material names, dimensions in Blender units,
    polygon budget, camera, missing textures and optionally manifold meshes.
    This checks technical requirements; visual/style matching must be inspected in images."""
    snapshot = _snapshot()
    objects = {o["name"]: o for o in snapshot["objects"]}
    checks = []
    def add(name, ok, actual):
        checks.append({"check": name, "passed": bool(ok), "actual": actual})
    for name in required_objects or []:
        add("object:" + name, name in objects, name in objects)
    for name, expected in (dimensions or {}).items():
        if len(expected) != 3:
            raise ToolFailure("invalid_dimensions", "Укажите три размера X/Y/Z")
        actual = objects.get(name, {}).get("dimensions")
        add("dimensions:" + name, actual is not None and all(abs(a - b) <= tolerance for a, b in zip(actual, expected)), actual)
    materials = {m["name"] for m in snapshot["materials"]}
    for name in required_materials or []:
        add("material:" + name, name in materials, name in materials)
    if max_polygons:
        polygons = sum(o["polygons"] for o in objects.values())
        add("polygon_budget", polygons <= max_polygons, polygons)
    if require_camera:
        add("camera", bool(snapshot["camera"]), snapshot["camera"])
    if require_textures:
        add("missing_textures", not snapshot["missing_textures"], snapshot["missing_textures"])
    if manifold_objects:
        result = run_json(f"""
import bpy, bmesh, json
result = {{}}
for name in {manifold_objects!r}:
    obj = bpy.data.objects.get(name)
    if not obj or obj.type != 'MESH':
        result[name] = {{'error': 'Mesh not found'}}
        continue
    bm = bmesh.new()
    try:
        bm.from_mesh(obj.data)
        result[name] = {{'non_manifold_edges': sum(not e.is_manifold for e in bm.edges)}}
    finally: bm.free()
print('{MARKER}' + json.dumps(result))
""")
        for name, value in result.items():
            add("manifold:" + name, value.get("non_manifold_edges") == 0, value)
    return {"passed": all(c["passed"] for c in checks), "checks": checks,
            "scene_revision": snapshot["scene_revision"], "visual_check_required": True}


# Passed with --python-expr: (re)starts the add-on server on this agent's port once the
# add-on has registered. The patched bridge also reads AGENTBOX_BLENDER_PORT itself.
ENSURE_SERVER_SCRIPT = """
import bpy, sys
_AB_PORT = {port}
_ab_attempts = [0]
def _agentbox_server_class():
    for module in list(sys.modules.values()):
        try:
            candidate = getattr(module, 'BlenderMCPServer', None)
        except Exception:
            continue
        if isinstance(candidate, type):
            return candidate
def _agentbox_ensure_server():
    _ab_attempts[0] += 1
    server = getattr(bpy.types, 'blendermcp_server', None)
    cls = type(server) if server is not None else _agentbox_server_class()
    if cls is None:
        return 0.5 if _ab_attempts[0] < 120 else None
    if server is not None and getattr(server, 'port', None) == _AB_PORT and getattr(server, 'running', False):
        return None
    if server is not None:
        try:
            server.stop()
        except Exception:
            pass
    server = bpy.types.blendermcp_server = cls(port=_AB_PORT)
    server.start()
    try:
        bpy.context.scene.blendermcp_port = _AB_PORT
        bpy.context.scene.blendermcp_server_running = server.running
    except Exception:
        pass
    print('AgentBox: Blender MCP server on port', _AB_PORT)
bpy.app.timers.register(_agentbox_ensure_server, first_interval=0.3, persistent=True)
"""


def _version_key(path: Path) -> tuple:
    digits = [int(part) for part in "".join(c if c.isdigit() else " " for c in path.parent.name).split()]
    return tuple(digits) or (0,)


def find_blender_executables() -> list[Path]:
    """Configured path first, then installed versions (newest first), Steam, .blend association, PATH."""
    candidates = []
    configured = str(getattr(runtime.config(), "blender_executable", "") or "").strip()
    if configured:
        candidates.append(Path(configured))
    for variable in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)"):
        root = os.environ.get(variable)
        if root:
            candidates += sorted(Path(root, "Blender Foundation").glob("*/blender.exe"), key=_version_key, reverse=True)
            candidates.append(Path(root, "Steam", "steamapps", "common", "Blender", "blender.exe"))
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"blendfile\shell\open\command") as key:
                command = winreg.QueryValue(key, None)
            executable = command.split('"')[1] if command.startswith('"') else command.split()[0]
            candidates.append(Path(executable))
        except (OSError, IndexError):
            pass
    found = shutil.which("blender")
    if found:
        candidates.append(Path(found))
    unique, seen = [], set()
    for candidate in candidates:
        key = os.path.normcase(str(candidate))
        if key not in seen and candidate.is_file():
            seen.add(key)
            unique.append(candidate)
    return unique


def launch_blender(blend_file: str = "", wait_seconds: int = 90) -> dict:
    """Start Blender for this agent on its configured add-on port and wait until it answers.
    Use when a tool reports blender_not_running (instead of run_command). blend_file opens
    a .blend. If Blender already answers, nothing is started and no file is reopened."""
    host, port = legacy._client.endpoint()
    if legacy._client.is_connected():
        state = run_json(f"import bpy, json\nprint('{MARKER}' + json.dumps({{'file': bpy.data.filepath, 'version': bpy.app.version_string}}))")
        return {"started": False, "already_running": True, "port": port, "file": state["file"],
                "blender_version": state["version"],
                "note": "Blender уже отвечает; файл не переоткрывался, чтобы не потерять несохранённые изменения."}
    if host not in ("127.0.0.1", "localhost", "::1"):
        raise ToolFailure("blender_remote", f"Blender настроен на другом компьютере ({host}); запустите его там")
    executables = find_blender_executables()
    if not executables:
        raise ToolFailure("blender_not_installed", "Blender не найден. Укажите blender_executable в config.json или установите Blender.")
    command = [str(executables[0])]
    if blend_file:
        target = __import__("tools").resolve_path(blend_file)
        if target.suffix.lower() != ".blend" or not target.is_file():
            raise ToolFailure("blend_file_not_found", f"Не найден файл .blend: {target}")
        command.append(str(target))
    command += ["--python-expr", ENSURE_SERVER_SCRIPT.replace("{port}", str(int(port)))]
    environment = dict(os.environ, AGENTBOX_BLENDER_PORT=str(int(port)))
    log_path = runtime.store().directory / "logs" / f"blender-{port}.log"
    flags = 0
    if os.name == "nt":
        # Detached: Blender keeps running when AgentBox restarts.
        flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP | 0x01000000  # BREAKAWAY_FROM_JOB
    began = time.monotonic()
    try:
        log = log_path.open("w", encoding="utf-8")
    except OSError:
        # The previous Blender may still hold its log open.
        log_path = log_path.with_name(f"blender-{port}-{uuid.uuid4().hex[:8]}.log")
        log = log_path.open("w", encoding="utf-8")
    with log:
        try:
            process = subprocess.Popen(command, env=environment, stdout=log, stderr=subprocess.STDOUT,
                                       stdin=subprocess.DEVNULL, creationflags=flags, close_fds=True)
        except OSError:
            if os.name != "nt":
                raise
            # A job object without breakaway permission rejects that flag.
            process = subprocess.Popen(command, env=environment, stdout=log, stderr=subprocess.STDOUT,
                                       stdin=subprocess.DEVNULL, creationflags=flags & ~0x01000000, close_fds=True)
    deadline = began + max(10, min(int(wait_seconds), 300))
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise ToolFailure("blender_exited", f"Blender завершился с кодом {process.returncode} при запуске",
                              log_file=str(log_path), log_tail=log_path.read_text(encoding="utf-8", errors="replace")[-2000:])
        if legacy._client.is_connected():
            try:
                state = run_json(f"import bpy, json\nprint('{MARKER}' + json.dumps({{'file': bpy.data.filepath, 'version': bpy.app.version_string}}))", 20)
                return {"started": True, "pid": process.pid, "executable": command[0], "port": port,
                        "file": state["file"], "blender_version": state["version"],
                        "seconds": round(time.monotonic() - began, 1), "log_file": str(log_path)}
            except ToolFailure:
                pass
        time.sleep(0.5)
    raise ToolFailure("blender_start_timeout", f"Blender запущен (PID {process.pid}), но аддон Blender MCP не ответил на порту {port} "
                      f"за {int(time.monotonic() - began)} с. Проверьте, что аддон включён.", True,
                      pid=process.pid, log_file=str(log_path))


OVERRIDES = {fn.__name__: fn for fn in (
    execute_blender_code, get_viewport_screenshot, get_multiview_screenshot,
    create_checkpoint, restore_checkpoint, list_checkpoints,
)}
EXTRA_BLENDER_TOOLS = [get_blender_context, validate_scene, render_preview, get_operation_status,
                       run_blender_script, launch_blender]
