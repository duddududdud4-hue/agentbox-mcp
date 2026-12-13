"""Bounded task summaries and evidence tied to concrete file/scene revisions."""
from __future__ import annotations

import hashlib
import json
import runtime
import tools
from state_store import ToolFailure, now

MAX_TRACKED_FILES = 32
MAX_HASH_BYTES = 32 * 1024 * 1024


def criteria_for(task: dict) -> list[dict]:
    existing = {c['requirement']: c for c in task.get('criteria', [])}
    return [existing.get(text) or {'id': hashlib.sha256(text.encode()).hexdigest()[:16],
            'requirement': text, 'status': 'unverified', 'evidence': [], 'notes': ''}
            for text in dict.fromkeys(task.get('requirements', []))]


def file_state(path: str) -> dict:
    target = tools.resolve_path(path)
    result = {'path': str(target), 'exists': target.is_file(), 'sha256': None}
    if result['exists']:
        if target.stat().st_size > MAX_HASH_BYTES:
            raise ToolFailure('tracked_file_too_large', 'Для проверки версии файла допустимо до 32 МБ', path=str(target))
        result['sha256'] = hashlib.sha256(target.read_bytes()).hexdigest()
    return result


def track_files(paths: list[str]) -> list[dict]:
    if paths and 'code' not in runtime.config().groups():
        raise ToolFailure('access_denied', 'Проверка файлов доступна в профиле с инструментами кода')
    if len(paths) > MAX_TRACKED_FILES:
        raise ToolFailure('too_many_files', 'Можно отслеживать до 32 файлов задачи')
    return [file_state(p) for p in dict.fromkeys(paths)]


def current_scene_revision(task: dict) -> str:
    revision = task.get('scene_revision', '')
    # Read persisted observations only: background work in Blender is never probed here.
    for operation in runtime.store().list('operation', task['id'], 100, order_updated=True):
        if operation['updated_at'] <= task.get('scene_observed_at', task['updated_at']):
            continue
        observed = (operation.get('result') or {}).get('scene_revision') or (
            operation.get('failure_details') or {}).get('scene_revision_after')
        if observed:
            return observed
    return revision


def capture_fact_sources(task: dict) -> dict:
    """Bind saved claims to observations, independently of criterion check baselines."""
    files, errors = [], []
    for saved in task.get('tracked_files', []):
        if 'code' not in runtime.config().groups():
            errors.append('file_observation_disabled_by_profile')
            break
        try:
            files.append(file_state(saved['path']))
        except (OSError, ToolFailure):
            errors.append(saved['path'])
    return {'files': files, 'scene_revision': current_scene_revision(task),
            'observed_at': now(), 'observation_errors': errors}


def evaluated_facts(task: dict, scene_revision: str | None = None) -> dict:
    """Report source freshness, not truth: the agent must recheck the actual claims."""
    snapshot = task.get('facts_observation') or {}
    result = {'facts_status': 'none', 'facts_stale': False, 'facts_stale_reasons': [],
              'facts_observed_at': snapshot.get('observed_at', ''),
              'facts_file_paths': [f['path'] for f in snapshot.get('files', [])],
              'facts_scene_revision': snapshot.get('scene_revision', '')}
    if not task.get('facts'):
        return result
    reasons = list(snapshot.get('observation_errors', []))
    for saved in snapshot.get('files', []):
        if 'code' not in runtime.config().groups():
            reasons.append('file_observation_disabled_by_profile')
            break
        try:
            current = file_state(saved['path'])
            if current['sha256'] != saved['sha256'] or current['exists'] != saved['exists']:
                reasons.append(saved['path'])
        except (OSError, ToolFailure):
            reasons.append(saved['path'])
    revision = current_scene_revision(task) if scene_revision is None else scene_revision
    if snapshot.get('scene_revision') and snapshot['scene_revision'] != revision:
        reasons.append('scene_revision')
    if reasons:
        result.update(facts_status='needs_review', facts_stale=True, facts_stale_reasons=sorted(set(reasons)))
    elif not snapshot.get('files') and not snapshot.get('scene_revision'):
        # Old statements have no observation baseline; never silently certify them on read.
        result.update(facts_status='unverified', facts_stale_reasons=['fact_sources_not_recorded'])
    else:
        result['facts_status'] = 'current'
    return result


def evaluated_criteria(task: dict, scene_revision: str | None = None) -> list[dict]:
    revision = current_scene_revision(task) if scene_revision is None else scene_revision
    results = []
    cache = {}
    for item in criteria_for(task):
        result = dict(item)
        stale = []
        for saved in item.get('checked_files', []):
            if 'code' not in runtime.config().groups():
                stale.append('file_observation_disabled_by_profile')
                break
            path = saved['path']
            if path not in cache:
                try:
                    cache[path] = file_state(path)
                except (OSError, ToolFailure):
                    cache[path] = None
            if cache[path] is None or cache[path]['sha256'] != saved['sha256'] or cache[path]['exists'] != saved['exists']:
                stale.append(path)
        checked_scene = item.get('checked_scene_revision', '')
        if checked_scene and revision and checked_scene != revision:
            stale.append('scene_revision')
        for evidence in item.get('evidence', []):
            if evidence.get('artifact_id'):
                try:
                    record = runtime.store().get('artifact', evidence['artifact_id'])
                    state = cache.setdefault(record['path'], None)
                    if state is None:
                        state = cache[record['path']] = file_state(record['path'])
                    if state['sha256'] != evidence.get('sha256'):
                        stale.append('artifact:' + record['id'])
                except (OSError, ToolFailure):
                    stale.append('artifact:' + evidence['artifact_id'])
        if stale:
            result.update(status='unverified', previous_status=item.get('status'), stale=True,
                          stale_reasons=sorted(set(stale)))
        else:
            result['stale'] = False
        results.append(result)
    return results


def resolve_evidence(task_id: str, evidence: list[dict], status: str) -> list[dict]:
    if len(evidence) > 20:
        raise ToolFailure('too_much_evidence', 'До 20 источников на одну проверку')
    resolved = []
    for entry in evidence:
        selectors = [kind for kind in ('artifact', 'job', 'operation') if entry.get(kind + '_id')]
        if len(selectors) != 1:
            raise ToolFailure('invalid_evidence', 'Источник: ровно один artifact_id, job_id или operation_id')
        kind = selectors[0]
        record = runtime.store().get(kind, entry[kind + '_id'])
        if record.get('task_id') not in ('', task_id):
            raise ToolFailure('evidence_task_mismatch', 'Источник относится к другой задаче')
        proof = {kind + '_id': record['id'], 'description': str(entry.get('description', ''))[:2000]}
        if kind == 'artifact':
            from artifact_tools import resolve_artifact
            _, path = resolve_artifact(record['id'])
            proof['sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
            if record.get('scene_revision'):
                proof['scene_revision'] = record['scene_revision']
        else:
            if status == 'passed' and record['status'] != 'complete':
                raise ToolFailure('evidence_not_successful', 'Для PASS операция или задание должны быть завершены успешно')
            proof.update(status=record['status'], checked_at=record['updated_at'])
            if record.get('checked_files'):
                proof['checked_files'] = record['checked_files']
            scene = (record.get('result') or {}).get('scene_revision') if isinstance(record.get('result'), dict) else ''
            if scene:
                proof['scene_revision'] = scene
            if status == 'passed' and record.get('files_changed_during_job'):
                raise ToolFailure('evidence_inputs_changed', 'Файлы изменились во время задания; выполните отдельную проверку результата')
            if status == 'passed' and record.get('file_observation_error'):
                raise ToolFailure('evidence_observation_failed', 'Не удалось зафиксировать файлы задания; выполните отдельную проверку')
        resolved.append(proof)
    return resolved


def record_check(task_id: str, criterion_id: str, status: str, evidence: list[dict], notes: str,
                 file_paths: list[str], scene_revision: str, expected_revision: int | None) -> dict:
    task = runtime.store().get('task', task_id)
    check = prepare_check(task, criterion_id, status, evidence, notes, file_paths, scene_revision)
    record = runtime.store().mutate('task', task_id, lambda saved: apply_check(saved, check), expected_revision)
    return {'task_id': task_id, 'revision': record['revision'],
            'criterion': next(c for c in evaluated_criteria(record) if c['id'] == criterion_id)}


def record_checks(task_id: str, checks: list[dict], expected_revision: int | None) -> dict:
    """Validate every check first, then save them in one transaction (all or none)."""
    if not isinstance(checks, list) or not 1 <= len(checks) <= 100:
        raise ToolFailure('invalid_checks', 'Передайте от 1 до 100 проверок')
    task = runtime.store().get('task', task_id)
    prepared = []
    for number, entry in enumerate(checks, 1):
        if not isinstance(entry, dict) or not entry.get('criterion_id') or entry.get('status') not in ('passed', 'failed', 'unverified'):
            raise ToolFailure('invalid_checks', f'Проверка {number}: нужны criterion_id и status=passed/failed/unverified')
        try:
            prepared.append(prepare_check(task, entry['criterion_id'], entry['status'], entry.get('evidence') or [],
                                          str(entry.get('notes', '')), entry.get('file_paths') or [],
                                          str(entry.get('scene_revision', ''))))
        except ToolFailure as error:
            details = dict(error.details, check=number, criterion_id=entry['criterion_id'])
            raise ToolFailure(error.code, f'Проверка {number} ({entry["criterion_id"]}): {error}', error.retryable,
                              **details) from error
    if len({c['criterion_id'] for c in prepared}) != len(prepared):
        raise ToolFailure('invalid_checks', 'Каждый criterion_id — не больше одного раза за вызов')

    def update(saved):
        for check in prepared:
            saved = apply_check(saved, check)
        return saved
    record = runtime.store().mutate('task', task_id, update, expected_revision)
    ids = {c['criterion_id'] for c in prepared}
    return {'task_id': task_id, 'revision': record['revision'], 'saved': len(prepared),
            'criteria': [{'id': c['id'], 'status': c['status'], 'stale': c.get('stale', False)}
                         for c in evaluated_criteria(record) if c['id'] in ids]}


def prepare_check(task: dict, criterion_id: str, status: str, evidence: list[dict], notes: str,
                  file_paths: list[str], scene_revision: str) -> dict:
    task_id = task['id']
    sources = resolve_evidence(task_id, evidence, status)
    paths = file_paths
    if not paths and 'code' in runtime.config().groups():
        paths = [f['path'] for f in task.get('tracked_files', [])]
    captured = [f for source in sources for f in source.get('checked_files', [])]
    paths = list(dict.fromkeys([*paths, *(f['path'] for f in captured)]))
    files = track_files(paths)
    actual_files = {f['path']: f for f in files}
    for saved in captured:
        if status == 'passed' and actual_files[saved['path']] != saved:
            raise ToolFailure('evidence_inputs_changed', 'Файл изменился после выполнения задания; повторите проверку')
    if status == 'passed' and (not sources and not files):
        raise ToolFailure('evidence_required', 'Для PASS укажите артефакт, успешную операцию/задание или проверенные файлы')
    if status == 'passed' and not notes.strip():
        raise ToolFailure('check_notes_required', 'Опишите, что именно проверено; наличие файла само по себе не доказывает качество')
    if status == 'passed' and any(not item['exists'] for item in files):
        raise ToolFailure('evidence_file_missing', 'Проверяемый файл отсутствует')
    artifact_revisions = {e['scene_revision'] for e in sources if e.get('scene_revision')}
    if len(artifact_revisions) > 1 or (scene_revision and artifact_revisions and artifact_revisions != {scene_revision}):
        raise ToolFailure('evidence_revision_mismatch', 'Артефакты относятся к разным версиям сцены')
    checked_scene = scene_revision or next(iter(artifact_revisions), '')
    return {'criterion_id': criterion_id, 'status': status, 'sources': sources, 'notes': notes,
            'files': files, 'checked_scene': checked_scene}


def apply_check(task: dict, check: dict) -> dict:
    status, checked_scene, files = check['status'], check['checked_scene'], check['files']
    criteria = criteria_for(task)
    selected = next((c for c in criteria if c['id'] == check['criterion_id']), None)
    if selected is None:
        raise ToolFailure('criterion_not_found', 'Критерий не найден; получите get_task_context',
                          criterion_id=check['criterion_id'])
    latest_scene = current_scene_revision(task)
    if status == 'passed' and checked_scene and latest_scene and checked_scene != latest_scene:
        raise ToolFailure('evidence_revision_mismatch', 'Сцена изменилась после получения доказательства',
                          criterion_id=check['criterion_id'])
    selected.update(status=status, evidence=check['sources'], notes=check['notes'][:8000], checked_files=files,
                    checked_scene_revision=checked_scene, checked_at=now(), assessment='agent_report')
    task['criteria'] = criteria
    observed = {item['path']: item for item in task.get('tracked_files', [])}
    observed.update({item['path']: item for item in files})
    if len(observed) > MAX_TRACKED_FILES:
        raise ToolFailure('too_many_files', 'Можно отслеживать до 32 файлов задачи')
    task['tracked_files'] = list(observed.values())
    if checked_scene:
        task['scene_revision'] = checked_scene
        task['scene_observed_at'] = now()
    if task.get('status') == 'complete' and status != 'passed':
        task['status'] = 'active'
    return task


def task_context(task_id: str, detail: str, max_characters: int, since: str, refresh_scene: bool) -> dict:
    task = runtime.store().get('task', task_id)
    result = dict(task, task_id=task_id)
    revision = current_scene_revision(task)
    result['scene_observation'] = 'saved_only'
    if refresh_scene:
        if 'blender' not in runtime.config().groups():
            raise ToolFailure('access_denied', 'Инструменты Blender отключены')
        import blender_agent
        # Same lock as every Blender tool; no write, reload or automatic retry.
        try:
            with runtime.endpoint_lock():
                context = blender_agent.get_blender_context(limit=1, include_materials=False)
            revision = context['scene_revision']
            result['scene_observation'] = 'live'
        except ToolFailure as error:
            result['scene_observation_error'] = {'code': error.code, 'message': str(error)}
    result['scene_revision'] = revision
    result.pop('facts_observation', None)
    result.update(evaluated_facts(task, revision))
    result['criteria'] = evaluated_criteria(task, revision)
    result['criteria_summary'] = {status: sum(c['status'] == status for c in result['criteria'])
                                  for status in ('passed', 'failed', 'unverified')}
    result['completion_ready'] = all(c['status'] == 'passed' for c in result['criteria'])
    from task_quality import quality_state
    result['quality'] = quality_state(task, revision)
    if result['quality']['review_required']:
        if result.get('scene_observation_error'):
            result['quality'].update(completion_ready=False, next_action='refresh_sources',
                next_instruction='Восстановите подключение к Blender и получите актуальное наблюдение сцены.')
            result['quality']['blockers'].append('live_scene_observation_failed')
        result['completion_ready'] = result['quality']['completion_ready']
    if result.get('status') == 'complete' and not result['completion_ready']:
        result.update(status='active', saved_status='complete')
    result['file_changes'] = []
    if task.get('tracked_files') and 'code' in runtime.config().groups():
        for old in task['tracked_files']:
            try:
                current = file_state(old['path'])
                if current['sha256'] != old['sha256'] or current['exists'] != old['exists']:
                    result['file_changes'].append(dict(current, previous_sha256=old['sha256']))
            except (OSError, ToolFailure) as error:
                result['file_changes'].append({'path': old['path'], 'error': str(error)})
    elif task.get('tracked_files'):
        result['file_observation'] = 'disabled_by_profile'
    limit = 30 if detail == 'full' else 5
    fields = {
        'artifact': ('id', 'filename', 'purpose', 'mime_type', 'scene_revision', 'updated_at'),
        'job': ('id', 'tool_name', 'status', 'operation_id', 'error_code', 'message', 'updated_at'),
        'operation': ('id', 'kind', 'status', 'checkpoint_id', 'updated_at'),
    }
    for kind, key in (('artifact', 'artifacts'), ('job', 'recent_jobs'), ('operation', 'recent_operations')):
        records = runtime.store().list(kind, task_id, limit, order_updated=True)
        if since:
            records = [r for r in records if r['updated_at'] > since]
        result[key] = records if detail == 'full' else [{k: r[k] for k in fields[kind] if k in r} for r in records]
    result['detail'] = detail
    if detail != 'full':
        result.pop('quality_reviews', None)
        if result.get('quality_review'):
            result['quality_review'] = {key: result['quality_review'].get(key)
                for key in ('status', 'summary', 'checked_at', 'assessment')}
    result['context_cursor'] = now()
    result['observation_limits'] = 'Файлы: tracked_files, файлы доказательств и сохранённые источники facts. Сцена: сохранённые наблюдения, если refresh_scene=false.'
    if detail != 'full':
        result.pop('tracked_files', None)
        result['criteria'] = [{k: v for k, v in c.items() if k not in ('checked_files',)} for c in result['criteria']]
    budget = max(4000, min(max_characters, 100000))
    omitted = {}
    for review in [result.get('quality_review'), *result.get('quality_reviews', [])]:
        if not review:
            continue
        while review.get('inspections') and len(json.dumps(result, ensure_ascii=False)) > budget - 400:
            review['inspections'].pop()
            omitted['review_inspections'] = omitted.get('review_inspections', 0) + 1
    # Keep criteria, IDs and continuation information; discard verbose history first.
    for key in ('recent_operations', 'recent_jobs', 'artifacts', 'completed_steps', 'decisions',
                'facts', 'facts_file_paths', 'facts_stale_reasons', 'assumptions', 'plan', 'criteria',
                'requirements', 'constraints', 'tracked_files', 'file_changes', 'quality_reviews'):
        values = result.get(key)
        while isinstance(values, list) and values and len(json.dumps(result, ensure_ascii=False)) > budget - 400:
            values.pop()
            omitted[key] = omitted.get(key, 0) + 1
    for key in ('brief', 'next_step', 'title'):
        value = result.get(key, '')
        if len(json.dumps(result, ensure_ascii=False)) > budget - 400 and len(value) > 200:
            result[key] = value[:200] + '…'
            omitted[key] = 'text truncated'
    if omitted:
        result['truncated_fields'] = omitted
        result['continuation'] = 'Запросите detail=full и больший max_characters; get_job_result/get_operation_status дают подробности операций.'
    return result
