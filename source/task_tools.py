"""Persistent agent task context, explicit requirements and resumable progress."""
from __future__ import annotations

from typing import Literal
import runtime
from state_store import ToolFailure
from task_context import (criteria_for, evaluated_criteria, track_files, task_context, record_check,
                          record_checks, capture_fact_sources, evaluated_facts)


def _task_result(record: dict, compact: bool = False) -> dict:
    # records.task_id is a parent relation; a task's public task_id is its own ID.
    result = dict(record, task_id=record["id"])
    result.pop('facts_observation', None)
    result.update(evaluated_facts(record))
    from task_quality import quality_state
    result['quality'] = quality_state(record)
    if result['quality']['review_required']:
        result['completion_ready'] = result['quality']['completion_ready']
        if result.get('status') == 'complete' and not result['completion_ready']:
            result.update(status='active', saved_status='complete')
    if compact:
        # Evidence, notes and review history are in get_task_context(detail="full").
        result.pop('quality_reviews', None)
        if result.get('quality_review'):
            result['quality_review'] = {k: result['quality_review'].get(k) for k in ('status', 'summary', 'checked_at')}
        result['criteria'] = [{k: c[k] for k in ('id', 'requirement', 'status', 'stale', 'stale_reasons') if k in c}
                              for c in evaluated_criteria(record)]
        result['tracked_files'] = [f['path'] for f in record.get('tracked_files', [])]
    return result


def _task_summary(record: dict) -> dict:
    full = _task_result(record)
    criteria = evaluated_criteria(record)
    return {key: full[key] for key in ('id', 'task_id', 'title', 'kind', 'status', 'saved_status', 'quality_mode',
                                       'revision', 'updated_at', 'facts_status', 'facts_stale', 'completion_ready')
            if key in full} | {
        'next_step': (full.get('next_step') or '')[:200],
        'criteria_summary': {s: sum(c['status'] == s for c in criteria) for s in ('passed', 'failed', 'unverified')},
        'next_action': full['quality'].get('next_action')}


def start_task(title: str, brief: str, kind: Literal["blender", "code", "content", "general"] = "general",
               requirements: list[str] | None = None, plan: list[str] | None = None,
               project_path: str = "", reference_ids: list[str] | None = None,
               constraints: list[str] | None = None, tracked_files: list[str] | None = None,
               quality_mode: Literal['standard', 'thorough'] = 'standard') -> dict:
    """Create a persistent task. Include the user's brief, measurable acceptance criteria,
    plan and reference artifact IDs. quality_mode=thorough requires evidence checks AND
    a separate critical review before completion (get_task_review/record_task_review,
    at most three cycles). Save the task ID; follow quality.next_action when resuming."""
    if not title.strip() or not brief.strip():
        raise ToolFailure("invalid_arguments", "Укажите название и задание")
    if len(requirements or []) > 100:
        raise ToolFailure('too_many_requirements', 'До 100 критериев на задачу')
    if quality_mode not in ('standard', 'thorough'):
        raise ToolFailure('invalid_arguments', 'quality_mode: standard или thorough')
    if quality_mode == 'thorough' and not any(r.strip() for r in requirements or []):
        raise ToolFailure('requirements_required', 'Для thorough нужны проверяемые requirements')
    if any(not r.strip() for r in requirements or []):
        raise ToolFailure('invalid_arguments', 'Критерии не могут быть пустыми')
    if runtime.config().access_mode == "blender" and kind not in ("blender", "general"):
        raise ToolFailure("access_denied", "В профиле Blender доступны только задачи Blender")
    for artifact_id in reference_ids or []:
        runtime.store().get("artifact", artifact_id)
    task = {
        "title": title, "brief": brief, "kind": kind, "requirements": requirements or [],
        "plan": plan or [], "completed_steps": [], "decisions": [], "next_step": "",
        "status": "active", "project_path": project_path, "reference_ids": reference_ids or [],
        "workspace": runtime.config().workspace, "checkpoint_id": "", "scene_revision": "",
        "constraints": constraints or [], "facts": [], "assumptions": [], "revision": 1,
        "scene_observed_at": '',
        "tracked_files": track_files(tracked_files or []),
        "quality_mode": quality_mode, "review_count": 0,
    }
    task['criteria'] = criteria_for(task)
    return _task_result(runtime.store().put("task", task))


def get_task_context(task_id: str, detail: Literal['summary', 'full'] = 'summary',
                     max_characters: int = 12000, since: str = '', refresh_scene: bool = False) -> dict:
    """Read bounded task context, facts/assumptions, criteria and actual tracked-file changes.
    Defaults to compact history without contacting Blender. For a live read-only scene
    observation request refresh_scene=true explicitly. facts_status reports source freshness:
    needs_review means files/scene changed; unverified means no source baseline was recorded.
    detail=full exposes saved evidence.
    Use context_cursor as since to filter recent records; save revision for concurrent updates."""
    return task_context(task_id, detail, max_characters, since, refresh_scene)


def update_task_context(task_id: str, next_step: str | None = None, completed_steps: list[str] | None = None,
                        decisions: list[str] | None = None, plan: list[str] | None = None,
                        requirements: list[str] | None = None,
                        status: Literal["active", "waiting", "complete", "cancelled"] | None = None,
                        checkpoint_id: str = "", scene_revision: str = "",
                        facts: list[str] | None = None, assumptions: list[str] | None = None,
                        constraints: list[str] | None = None, tracked_files: list[str] | None = None,
                        expected_revision: int | None = None) -> dict:
    """Persist factual progress and accepted decisions. Mark complete only after checking
    the requirements and actual artifacts; do not invent successful checks.
    Saving facts binds them to the current tracked files and observed scene revision.
    Re-read their sources before replacing facts; source freshness does not prove truth.
    Omitted fields preserve saved values; status=null and next_step=null do so too.
    To clear next_step, explicitly pass "";
    to clear a list, pass []. To change task status, pass status explicitly."""
    files = track_files(tracked_files) if tracked_files is not None else None
    if len(requirements or []) > 100:
        raise ToolFailure('too_many_requirements', 'До 100 критериев на задачу')
    if checkpoint_id:
        runtime.store().get("checkpoint", checkpoint_id)

    def update(task):
        if task.get('quality_mode') == 'thorough' and requirements is not None and not requirements:
            raise ToolFailure('requirements_required', 'Нельзя удалить все критерии задачи thorough')
        if any(not r.strip() for r in requirements or []):
            raise ToolFailure('invalid_arguments', 'Критерии не могут быть пустыми')
        before_constraints = task.get('constraints', [])
        if next_step is not None:
            task['next_step'] = next_step
        if status is not None:
            task['status'] = status
        for key, value in (("completed_steps", completed_steps), ("decisions", decisions),
                           ("plan", plan), ("requirements", requirements), ('facts', facts),
                           ('assumptions', assumptions), ('constraints', constraints)):
            if value is not None:
                task[key] = value
        if files is not None:
            task['tracked_files'] = files
        if checkpoint_id:
            task['checkpoint_id'] = checkpoint_id
        if scene_revision:
            task['scene_revision'] = scene_revision
            from state_store import now
            task['scene_observed_at'] = now()
        if facts is not None:
            task['facts_observation'] = capture_fact_sources(task) if facts else {}
        task['criteria'] = evaluated_criteria(task, scene_revision or None)
        if constraints is not None and constraints != before_constraints:
            for criterion in task['criteria']:
                criterion.update(status='unverified', stale=True, stale_reasons=['constraints_changed'])
        if task['status'] == 'complete':
            incomplete = [c['id'] for c in task['criteria'] if c['status'] != 'passed']
            if incomplete:
                raise ToolFailure('criteria_unverified', 'Задача имеет непроверенные или невыполненные критерии; используйте record_task_check',
                                  criterion_ids=incomplete)
            from task_quality import require_completion
            require_completion(task)
        return task
    return _task_result(runtime.store().mutate('task', task_id, update, expected_revision), compact=True)


def record_task_check(task_id: str, criterion_id: str,
                      status: Literal['passed', 'failed', 'unverified'],
                      evidence: list[dict] | None = None, notes: str = '',
                      file_paths: list[str] | None = None, scene_revision: str = '',
                      expected_revision: int | None = None) -> dict:
    """Record a criterion check with evidence and exact file/scene versions.
    Evidence entries: artifact_id, job_id OR operation_id, optionally description.
    PASS needs evidence or existing file_paths, and notes describing the actual check.
    An artifact/file's existence does not itself prove visual or functional correctness:
    assessment is the agent's report. Subsequent file/scene changes invalidate the check.
    Save full scene_revision. A new chat can inspect the evidence with detail=full."""
    result = record_check(task_id, criterion_id, status, evidence or [], notes,
                          file_paths or [], scene_revision, expected_revision)
    from task_quality import quality_state
    result['quality'] = quality_state(runtime.store().get('task', task_id))
    return result


def record_task_checks(task_id: str, checks: list[dict], expected_revision: int | None = None) -> dict:
    """Record several criterion checks in ONE call, all or none. Each entry has the fields of
    record_task_check: criterion_id, status (passed/failed/unverified), notes, and evidence
    and/or file_paths, optionally scene_revision. Use it instead of one call per criterion."""
    result = record_checks(task_id, checks, expected_revision)
    from task_quality import quality_state
    result['quality'] = quality_state(runtime.store().get('task', task_id))
    return result


def list_tasks(status: str = "", limit: int = 50) -> dict:
    """List persisted tasks (short summaries) so a new chat can recover a task ID;
    read one with get_task_context."""
    tasks = runtime.store().list("task", limit=limit)
    return {"tasks": [_task_summary(t) for t in tasks if not status or t["status"] == status]}


def get_agent_instructions(client: Literal["auto", "viktor", "notion", "general"] = "auto") -> dict:
    """Read operating instructions for MCP clients (Viktor, Notion, Claude, ChatGPT).
    Pass client='viktor' for concise local PC/coding workflow without Notion-specific steps."""
    from task_quality import MASTER_PROMPT, MAX_REVIEW_CYCLES
    import project_profile
    selected = VIKTOR_SKILL_INSTRUCTIONS if client == "viktor" else AGENT_INSTRUCTIONS
    selected_prompt = VIKTOR_MASTER_PROMPT if client == "viktor" else MASTER_PROMPT
    return {"instructions": selected, "profile": runtime.config().access_mode,
            "enabled_groups": sorted(runtime.config().groups()), "master_prompt": selected_prompt,
            "viktor_instructions": VIKTOR_SKILL_INSTRUCTIONS, "viktor_prompt": VIKTOR_MASTER_PROMPT,
            "client": client,
            "project_tool_profile": project_profile.describe(runtime.config().workspace),
            "quality_protocol": {'mode': 'thorough', 'max_review_cycles': MAX_REVIEW_CYCLES,
                                 'host_reasoning_effort': 'not_controlled_by_mcp',
                                 'review_assessment': 'agent_report', 'own_llm_calls': False}}


VIKTOR_MASTER_PROMPT = (
    "Используй подключённый AgentBox MCP для работы с локальным ПК и проектом пользователя: "
    "читай файлы через read_files/search_code, правь через apply_edits (с expected_sha256) или write_file, "
    "проверяй реальный результат через run_command и git_diff. Для простых задач работай напрямую без start_task; "
    "для сложных многошаговых задач веди контекст через start_task/update_task_context."
)

VIKTOR_SKILL_INSTRUCTIONS = """Ты работаешь с локальным ПК пользователя через AgentBox MCP.
Работай напрямую, быстро и без лишних церемоний:
1. Код и файлы: для обзора используй get_project_context и search_code, читай порциями через read_files (возвращает sha256). Правь существующие файлы через apply_edits с expected_sha256; полные пути открывают файлы вне рабочей папки.
2. Команды и проверки: запускай тесты, сборки и скрипты через run_command (PowerShell UTF-8), а длинные процессы через start_job + get_job_status. Никогда не выдумывай успех — проверяй код возврата, git_status и git_diff.
3. Задачи и контекст: на быстрых/обычных запросах не трать вызовы на start_task/рецензии. Используй start_task + update_task_context только для крупных многошаговых задач или когда пользователь явно просит thorough-режим.
4. Экономия токенов: если Blender/Desktop не нужны в проекте, можно отфильтровать инструменты через .agentbox.json в корне проекта ({"enabled_groups": ["code", "tasks", "artifacts", "browser"], "disabled_tools": []}).
5. Браузер, ПК и Blender: browser_* работает в отдельном Chromium, desktop_* — с окнами Windows (сверяй текст после ввода), Blender — через get_blender_context / execute_blender_code / run_blender_script / render_preview."""


AGENT_INSTRUCTIONS = """Ты работаешь с AgentBox MCP.
Если запрос включает «AgentBox thorough», создай start_task с quality_mode="thorough",
непустыми проверяемыми requirements и исходными tracked_files для кода. Сохрани также
существенные ограничения. Режим задачи нельзя понизить ради обхода проверки.
После выполнения запиши record_task_check для каждого критерия, затем get_task_review:
проверь реальный результат ещё раз, целенаправленно ищи дефекты, пропуски и нарушения
ограничений. record_task_review требует по каждому критерию challenge, observation,
result и актуальный review_token. Следуй quality.next_action; failed возвращает критерий
на исправление, изменения результата требуют нового ревью. Максимум 3 цикла ревью:
если completion_ready=false и next_action=stop, сохрани waiting и оставшиеся проблемы.
Не создавай новую задачу для обнуления лимита. Один цикл достаточен, если недостатков
не обнаружено; повторять PASS без причины не нужно. Перед итогом сохрани status=complete;
если сервер его отклонил, задача не завершена. MCP не задаёт reasoning effort модели
Notion и не содержит собственного ИИ. Нужны реальные проверки, а не обещание «думать дольше».
Ревью — отчёт того же агента; MCP проверяет полноту, источники и актуальность, но не
доказывает смысловую правильность. Не придумывай наблюдения и не раскрывай внутренние
рассуждения: запиши способ проверки, факт результата и ограничения.
Сначала прочитай задание и доступные референсы. Для сложной работы создай задачу start_task:
сохрани цель, требования, план и reference_ids. При продолжении вызови get_task_context
и сверяй сохранённое состояние с фактическими файлами или сценой.
Сохраняй ограничения в constraints, подтверждённые факты в facts, догадки в assumptions.
facts_status=current означает только неизменность связанных источников, а не доказанную
истинность. При needs_review или unverified перечитай источники и перепроверь утверждения
перед использованием. facts_stale_reasons показывает причину. Обновляй facts явно после
перепроверки; MCP не переписывает их текст сам. Факты привязаны ко всем tracked_files
и сохранённой версии сцены на момент записи; постороннее изменение тоже требует сверки.
При записи фактов Blender передавай полную scene_revision последнего наблюдения.
Контекст по умолчанию краткий; при необходимости запроси detail=full. tracked_files
показывает изменения файлов. Используй expected_revision при записи контекста, чтобы
не затереть параллельное обновление. Для каждого requirements получи criterion_id из
criteria и запиши record_task_check с доказательством и описанием фактической проверки.
Несколько проверок записывай одним вызовом record_task_checks.
Изменения файлов/сцены делают проверку устаревшей. Статус complete доступен после PASS
всех критериев. Наличие картинки не доказывает её качество; сначала просмотри её.
Перед завершением задачи Blender запроси get_task_context(refresh_scene=true) и сверяй
полную текущую scene_revision с версиями проверок. По умолчанию MCP читает сохранённые
наблюдения сцены. Для кода укажи исходные файлы в tracked_files до запуска проверок.
Blender: начни с get_blender_context. Если ответ blender_not_running, вызови launch_blender
(можно blend_file=путь), а не run_command. Не очищай существующую сцену без требования пользователя.
execute_blender_code — один обмен с Blender: ответ содержит output, scene_revision, scene_changed,
created_objects; контекст сцены только при inspect_after=true. Код, который только читает сцену,
запускай с read_only=true: scene_revision не изменится и проверки не устареют.
checkpoint=true (копия .blend) — только перед рискованными изменениями; по умолчанию копия не пишется.
namespace="имя" сохраняет переменные и функции между вызовами. Скрипт проекта запускай
run_blender_script(path, args): ARGS, sys.argv, __file__, папка скрипта в sys.path, изменённые
соседние модули перезагружаются. Картинку получай в том же ответе: show_images=[путь] или
ab_show(путь) в коде; render_preview рендерит камеру и сразу возвращает изображение.
Новые объекты задачи (с task_id) попадают в коллекцию AgentBox_<task>; пустые коллекции не создаются.
Для повторяемых изменений используй уникальный operation_id с task_id, например task_id + ':pose:1'.
Повтор с тем же ID допустим только для той же операции с теми же аргументами.
Не повторяй операцию после таймаута, пока не проверишь её статус: она могла выполниться.
При ошибке execute_blender_code первым идёт traceback с номерами строк кода; проверь
scene_changed, created_objects и changes_partially_applied. Не повторяй её автоматически.
scene_revision передавай целиком, без сокращения.
Проверяй геометрию по ракурсам, затем материалы и свет через render_preview.
Запрашивай крупные изображения важных деталей. Проверяй измеримые требования validate_scene.
Исполняемый Python и успешный ответ инструмента сами по себе не доказывают качество результата.
Код: изучи get_project_context, найди нужные участки search_code, читай файлы порциями.
Относительные пути считаются от рабочей папки; файлы в других местах открывай файловыми
инструментами по полному пути (например E:/project/file.py), а не через run_command.
Для изменяемого файла запроси get_project_instructions: правила от корня к его папке.
inspect_code даёт symbols/definition/references/diagnostics для Python и TS/JS.
Для definition/references передай строку и столбец (оба с 1). Для проекта с зависимостями
читай ограничения анализа и project_files_truncated; пустая диагностика не заменяет тесты.
Правь apply_edits с expected_sha256: sha256 есть в заголовке read_file и в ответе write_file/edit_file.
Несколько правок одного файла передавай одним вызовом; разница CRLF/LF при сравнении не важна.
Ошибки edit_target_not_found и edit_not_unique называют строки и current_sha256.
Сохраняй чужие изменения. Проверяй результат подходящими
командами и показывай фактический diff. Долгие команды запускай через start_job и проверяй статус.
Лишние для проекта инструменты скрывает файл .agentbox.json в рабочей папке:
{"enabled_groups": ["tasks","artifacts","code","blender","browser"], "disabled_tools": []};
клиент увидит новый список при переподключении. Текущий профиль — в get_agent_instructions.
Изображения: один раз проверь зрение get_vision_probe. Назови число на картинке.
В режиме auto клиент Notion получает временную ссылку вместо base64. Если изображение
не открылось автоматически, попробуй открыть image_url средствами клиента или получить
get_artifact_link. Успешная загрузка ссылки не доказывает, что модель видит изображение.
В Notion при необходимости скачай image_url и открой файл встроенным просмотром
изображений клиента. Это подтверждённый в реальной проверке способ увидеть картинку;
после открытия опиши видимые детали. Не заменяй зрение OCR или чтением HTML/метаданных.
Если изображения не доступны модели, сообщи это; не описывай невидимые изображения по догадке.
Референсы передавай register_reference; история Notion не попадает в MCP автоматически.
Визуализации создавай create_visualization, проверяй через браузерный снимок или view_artifact.
После этапов обновляй update_task_context: факты, решения, следующий шаг, оставшиеся проблемы.
Не переданные поля сохраняются. Для очистки next_step передай пустую строку, для списка — [].
Для смены статуса передавай status явно; запись facts не переводит waiting в active.
При обрыве связи перечитай контекст задачи, статус job/operation перед повтором записи.
Долгий рендер запускай через start_job; прогресс задания узнавай через
get_job_status с рекомендуемым интервалом.
Завершай после проверки критериев. Укажи файлы/артефакты, проведённые проверки и ограничения.
При работе с ПК выбирай конкретные окна и процессы; проверяй состояние перед вводом.
Ошибки isError=true требуют исправления причины. Не выдавай их за выполненную работу.
start_task/get_task_context возвращают task_id=id. Для браузера сначала get_browser_status.
После desktop_type проверяй содержимое целевого документа; typed_characters подтверждает
отправленный ввод, но не чтение текста приложением."""


ALL_TASK_TOOLS = [start_task, get_task_context, update_task_context, list_tasks, get_agent_instructions]
ALL_TASK_TOOLS += [record_task_check, record_task_checks]
from task_quality import get_task_review, record_task_review
ALL_TASK_TOOLS += [get_task_review, record_task_review]
