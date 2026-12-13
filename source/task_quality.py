"""A bounded, evidence-aware review contract; it does not control the host model."""
from __future__ import annotations

import hashlib
import json

import runtime
from state_store import ToolFailure, now
from task_context import current_scene_revision, evaluated_criteria, evaluated_facts, file_state

MAX_REVIEW_CYCLES = 3
MASTER_PROMPT = (
    'Работай в режиме AgentBox thorough: создай start_task с quality_mode="thorough", '
    'целью и проверяемыми критериями. Изучи исходные данные, выполни задачу и проверь '
    'реальный результат инструментами; сохрани record_task_check для каждого критерия. '
    'Затем вызови get_task_review, по каждому критерию найди возможный дефект и проверь '
    'его по результату; запиши record_task_review. Исправляй обнаруженное и повторяй '
    'проверки по next_action MCP, максимум 3 цикла ревью. Заверши только при '
    'completion_ready=true. Если проверка недоступна или лимит исчерпан, сохрани '
    'незавершённое состояние и назови проблемы. В ответе кратко: результат, проверки, ограничения.'
)

REVIEW_INSTRUCTIONS = (
    'Это отдельная критическая проверка готового результата. Для каждого criterion_id '
    'выбери конкретный способ обнаружить дефект, пропуск или нарушение ограничения '
    '(challenge), выполни проверку реального результата доступными инструментами и '
    'запиши фактическое наблюдение (observation) и result=passed/failed/unverified. '
    'Для кода проверяй поведение и граничные случаи; для текста — источники, полноту '
    'и противоречия; для визуальной работы — саму картинку и детали, для Blender '
    'также ракурсы, геометрию и рендер. Не добавляй проверки, не относящиеся к задаче. '
    'Не подменяй наблюдение словами «всё проверено». Не требуется раскрывать внутренние '
    'рассуждения: нужны только способ проверки и её результат. '
    'record_task_review принимает inspections=[{criterion_id, challenge, observation, result}] '
    'и review_token из этого ответа. PASS критериев — отчёт агента, а не независимая оценка ИИ.'
)


def uses_scene(task: dict) -> bool:
    return task.get('kind') == 'blender' or bool(task.get('scene_revision')) or any(
        c.get('checked_scene_revision') for c in task.get('criteria', []))


def observe_scene(task: dict) -> str | None:
    """Live observation at the review and completion boundaries, never an automatic edit."""
    if not uses_scene(task):
        return None
    if 'blender' not in runtime.config().groups():
        raise ToolFailure('review_observation_failed', 'Для проверки сцены включите инструменты Blender')
    import blender_agent
    with runtime.blender_lock:
        return blender_agent.get_blender_context(limit=1, include_materials=False)['scene_revision']


def review_snapshot(task: dict, scene_revision: str | None = None) -> dict:
    scene = current_scene_revision(task) if scene_revision is None else scene_revision
    criteria = evaluated_criteria(task, scene)
    facts = evaluated_facts(task, scene)
    paths = {f['path'] for f in task.get('tracked_files', [])}
    for criterion in criteria:
        paths.update(f['path'] for f in criterion.get('checked_files', []))
    files, errors = [], []
    references = []
    for artifact_id in task.get('reference_ids', []):
        try:
            from artifact_tools import resolve_artifact
            _, path = resolve_artifact(artifact_id)
            references.append({'artifact_id': artifact_id, 'sha256': hashlib.sha256(path.read_bytes()).hexdigest()})
        except (OSError, ToolFailure):
            errors.append('reference:' + artifact_id)
    if paths and 'code' not in runtime.config().groups():
        errors.append('file_observation_disabled_by_profile')
    else:
        for path in sorted(paths):
            try:
                files.append(file_state(path))
            except (OSError, ToolFailure):
                errors.append(path)
    # All active jobs, including ones outside the bounded context history.
    with runtime.store().connect() as db:
        pending = [row['id'] for row in db.execute(
            "SELECT id FROM records WHERE kind='job' AND task_id=? "
            "AND json_extract(payload,'$.status') IN ('queued','running','cancelling') ORDER BY id",
            (task['id'],))]
    data = {
        'task_id': task['id'], 'brief': task.get('brief', ''), 'kind': task.get('kind'),
        'quality_mode': task.get('quality_mode', 'standard'),
        'project_path': task.get('project_path', ''), 'constraints': task.get('constraints', []),
        'reference_ids': task.get('reference_ids', []), 'references': references, 'criteria': criteria,
        'facts': task.get('facts', []), 'facts_state': facts,
        'assumptions': task.get('assumptions', []), 'files': files, 'scene_revision': scene,
        'observation_errors': errors, 'pending_jobs': pending,
    }
    legacy = hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    parts = {key: _digest(data[key]) for key in TOKEN_PARTS}
    return dict(data, review_token=_digest(parts), review_token_parts=parts, legacy_review_token=legacy)


# What a review actually inspected. Notes (facts/assumptions) and their observation time are
# excluded: saving them with status="complete" must not invalidate a passed review. Stale
# facts still block completion separately (facts_stale).
TOKEN_PARTS = ('task_id', 'brief', 'kind', 'quality_mode', 'project_path', 'constraints', 'reference_ids',
               'references', 'criteria', 'files', 'scene_revision', 'observation_errors', 'pending_jobs')
TOKEN_VERSION = 2


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def review_staleness(review: dict, snapshot: dict) -> list[str]:
    """Names of the inputs that changed since the review; [] when it is current."""
    if not review:
        return []
    if review.get('token_version') != TOKEN_VERSION:
        return [] if review.get('review_token') == snapshot['legacy_review_token'] else ['inputs_changed']
    if review.get('review_token') == snapshot['review_token']:
        return []
    saved = review.get('token_parts') or {}
    return [key for key, value in snapshot['review_token_parts'].items() if saved.get(key) != value] or ['inputs_changed']


def quality_state(task: dict, scene_revision: str | None = None, snapshot: dict | None = None) -> dict:
    if task.get('quality_mode', 'standard') != 'thorough':
        return {'mode': 'standard', 'review_required': False}
    snapshot = snapshot or review_snapshot(task, scene_revision)
    criteria = snapshot['criteria']
    review = task.get('quality_review') or {}
    count = task.get('review_count', 0)
    stale_reasons = review_staleness(review, snapshot)
    stale = bool(stale_reasons)
    blockers = []
    if not criteria:
        blockers.append('requirements_required')
    if any(c['status'] != 'passed' for c in criteria):
        blockers.append('criteria_unverified')
    if snapshot['pending_jobs']:
        blockers.append('jobs_pending')
    if snapshot['observation_errors']:
        blockers.append('observation_failed')
    if snapshot['facts_state']['facts_stale']:
        blockers.append('facts_stale')
    review_passed = bool(review) and review.get('status') == 'passed' and not stale
    if not review_passed:
        blockers.append('review_required')
    ready = not blockers
    exhausted = count >= MAX_REVIEW_CYCLES and not ready
    if task.get('status') == 'cancelled':
        action = 'stop'
    elif ready:
        action = 'complete'
    elif exhausted:
        action = 'stop'
    elif not criteria:
        action = 'define_criteria'
    elif snapshot['pending_jobs']:
        action = 'wait_for_jobs'
    elif snapshot['observation_errors'] or snapshot['facts_state']['facts_stale']:
        action = 'refresh_sources'
    elif any(c['status'] == 'failed' for c in criteria):
        action = 'repair'
    elif any(c['status'] != 'passed' for c in criteria):
        action = 'verify'
    else:
        action = 'review'
    directions = {
        'define_criteria': 'Сохраните непустые проверяемые requirements через update_task_context.',
        'wait_for_jobs': 'Дождитесь задания и прочитайте его результат; незавершённое задание не доказательство.',
        'refresh_sources': 'Перечитайте изменившиеся/недоступные источники и явно обновите facts и проверки.',
        'repair': 'Исправьте проваленные критерии и повторите record_task_check, затем получите новое ревью.',
        'verify': 'Проверьте каждый непроверенный критерий инструментами и запишите record_task_check.',
        'review': 'Вызовите get_task_review; ищите конкретные недостатки и запишите record_task_review.',
        'complete': 'Можно вызвать update_task_context(status="complete") и дать краткий проверенный итог.',
        'stop': 'Остановите цикл. Сохраните status="waiting" и next_step с проблемами; не выдавайте задачу за готовую.',
    }
    if stale:
        directions['review'] = ('Ревью устарело: изменилось ' + ', '.join(stale_reasons)
                                + '. Вызовите get_task_review и запишите record_task_review заново.')
    return {
        'mode': 'thorough', 'review_required': True, 'review_count': count,
        'max_review_cycles': MAX_REVIEW_CYCLES, 'review_status': review.get('status', 'missing'),
        'review_stale': stale, **({'review_stale_reasons': stale_reasons} if stale else {}),
        'completion_ready': ready, 'blockers': blockers,
        'next_action': action, 'next_instruction': directions[action], 'budget_exhausted': exhausted,
        'pending_job_ids': snapshot['pending_jobs'],
        'assessment': 'agent_report_with_server_validated_sources',
        'scene_observation': 'live' if scene_revision is not None else 'saved_only',
    }


def require_completion(task: dict) -> None:
    if task.get('quality_mode', 'standard') != 'thorough':
        return
    state = quality_state(task, observe_scene(task))
    if not state['completion_ready']:
        reasons = ', '.join(state['blockers'])
        if state.get('review_stale_reasons'):
            reasons += ' (ревью устарело: изменилось ' + ', '.join(state['review_stale_reasons']) + ')'
        raise ToolFailure('quality_review_required', 'Режим thorough: результат ещё не прошёл актуальную критическую проверку: '
                          + reasons + '. ' + state['next_instruction'], quality=state)


def get_task_review(task_id: str) -> dict:
    """Get the next quality action and an exact review token. For thorough tasks,
    inspect each criterion's real result and try to find a concrete defect before
    record_task_review. Blender is observed live. This tool does not call an LLM."""
    task = runtime.store().get('task', task_id)
    if task.get('quality_mode') != 'thorough':
        raise ToolFailure('quality_mode_required', 'Создайте задачу с quality_mode="thorough"')
    scene = observe_scene(task)
    snapshot = review_snapshot(task, scene)
    # The token covers the full snapshot; the response shows what a reviewer needs to read.
    criteria = [{'id': c['id'], 'requirement': c['requirement'], 'status': c['status'],
                 'notes': (c.get('notes') or '')[:1500], 'stale': c.get('stale', False),
                 **({'stale_reasons': c['stale_reasons']} if c.get('stale_reasons') else {}),
                 'evidence': [{k: v for k, v in e.items() if k.endswith('_id') or k == 'description'}
                              for e in c.get('evidence', [])]} for c in snapshot['criteria']]
    previous = task.get('quality_review')
    if previous:
        previous = {k: previous.get(k) for k in ('status', 'summary', 'checked_at', 'inspections')}
    return {
        'task_id': task_id, 'revision': task['revision'], 'review_token': snapshot['review_token'],
        'quality': quality_state(task, scene, snapshot), 'brief': task['brief'],
        'criteria': criteria, 'constraints': snapshot['constraints'],
        'reference_ids': snapshot['reference_ids'], 'facts': snapshot['facts'],
        'facts_state': {k: v for k, v in snapshot['facts_state'].items() if k in ('facts_status', 'facts_stale', 'facts_stale_reasons')},
        'assumptions': snapshot['assumptions'],
        'files': [{'path': f['path'], 'exists': f['exists']} for f in snapshot['files']],
        'scene_revision': snapshot['scene_revision'],
        'previous_review': previous, 'instructions': REVIEW_INSTRUCTIONS,
    }


def record_task_review(task_id: str, review_token: str, inspections: list[dict], summary: str,
                       expected_revision: int | None = None) -> dict:
    """Save a separate critical review of EVERY criterion. inspections entries require
    criterion_id, challenge (defect to test), observation (actual result), result
    passed/failed/unverified. Use the token from get_task_review; changed inputs reject
    the review. Failed inspections reopen criteria. At most three review cycles.
    This is an agent report, not an independent model review or reasoning-effort setting."""
    if not isinstance(summary, str) or not summary.strip() or len(summary) > 4000:
        raise ToolFailure('invalid_review', 'Нужен краткий итог ревью, до 4000 символов')
    if not 1 <= len(inspections) <= 100:
        raise ToolFailure('invalid_review', 'Проверьте каждый критерий; от 1 до 100 наблюдений')
    normalized = []
    for entry in inspections:
        if not isinstance(entry, dict) or entry.get('result') not in ('passed', 'failed', 'unverified'):
            raise ToolFailure('invalid_review', 'Каждая проверка требует result=passed/failed/unverified')
        if any(not isinstance(entry.get(k), str) or not entry[k].strip() or len(entry[k]) > 4000
               for k in ('criterion_id', 'challenge', 'observation')):
            raise ToolFailure('invalid_review', 'Укажите criterion_id, конкретный challenge и фактическое observation')
        normalized.append({k: entry[k].strip() for k in ('criterion_id', 'challenge', 'observation', 'result')})
    request_digest = hashlib.sha256(json.dumps([review_token, normalized, summary], sort_keys=True).encode()).hexdigest()

    def update(task):
        if task.get('quality_mode') != 'thorough':
            raise ToolFailure('quality_mode_required', 'Ревью доступно для задач thorough')
        if task.get('status') == 'cancelled':
            raise ToolFailure('task_cancelled', 'Задача отменена')
        scene = observe_scene(task)
        snapshot = review_snapshot(task, scene)
        if review_token != snapshot['review_token']:
            raise ToolFailure('review_inputs_changed', 'Результат или критерии изменились; получите новое get_task_review')
        state = quality_state(task, scene, snapshot)
        if task.get('review_count', 0) >= MAX_REVIEW_CYCLES:
            raise ToolFailure('review_budget_exhausted', 'Три цикла ревью исчерпаны; сохраните проблемы и остановитесь')
        if state['next_action'] not in ('review', 'complete'):
            raise ToolFailure('review_not_ready', 'Сначала выполните действие из quality.next_action', quality=state)
        ids = [entry['criterion_id'] for entry in normalized]
        if len(ids) != len(set(ids)) or set(ids) != {c['id'] for c in snapshot['criteria']}:
            raise ToolFailure('review_coverage_required', 'Нужна ровно одна критическая проверка каждого criterion_id')
        review_status = 'passed' if all(i['result'] == 'passed' for i in normalized) else 'failed'
        # A failed review cannot coexist with the old PASS for that criterion.
        task['criteria'] = snapshot['criteria']
        by_id = {c['id']: c for c in task['criteria']}
        for entry in normalized:
            if entry['result'] != 'passed':
                by_id[entry['criterion_id']].update(status=entry['result'], notes='Ревью: ' + entry['observation'])
        task['review_count'] = task.get('review_count', 0) + 1
        task['quality_review'] = {
            'status': review_status, 'review_token': review_token, 'request_digest': request_digest,
            'token_version': TOKEN_VERSION, 'token_parts': snapshot['review_token_parts'],
            'inspections': normalized, 'summary': summary.strip(), 'checked_at': now(),
            'assessment': 'agent_report', 'scene_observation': state['scene_observation'],
        }
        task['quality_reviews'] = [*task.get('quality_reviews', []), task['quality_review']]
        if scene is not None:
            task['scene_revision'] = scene
            task['scene_observed_at'] = now()
        if review_status != 'passed' and task.get('status') == 'complete':
            task['status'] = 'active'
        return task

    # Exact retry of a saved review does not spend another cycle or increment revision.
    with runtime.store().lock:
        existing = runtime.store().get('task', task_id)
        if (existing.get('quality_review') or {}).get('request_digest') == request_digest:
            if expected_revision is not None and existing['revision'] != expected_revision:
                raise ToolFailure('context_changed', 'Перечитайте контекст', current_revision=existing['revision'])
            saved = existing
        else:
            saved = runtime.store().mutate('task', task_id, update, expected_revision)
    state = quality_state(saved)
    return {'task_id': task_id, 'revision': saved['revision'], 'review': saved['quality_review'],
            'quality': state, 'completion_ready': state['completion_ready']}
