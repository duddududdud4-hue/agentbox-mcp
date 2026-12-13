"""Measured MCP tool calls and busy wall time; text token estimates, never model billing."""
import json
import logging
import math
import time
import uuid
from datetime import datetime, timedelta, timezone
import runtime


def estimate_tokens(value):
    # Mixed Russian/English/code: conservative heuristic, no tokenizer/API dependency.
    if hasattr(value, 'content'):
        value = '\n'.join(block.text for block in value.content if getattr(block, 'type', '') == 'text')
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return math.ceil(len(text) / 3.5)


def schema(store):
    with store.connect() as db:
        db.execute('''CREATE TABLE IF NOT EXISTS usage_calls (
            id TEXT PRIMARY KEY, tool TEXT NOT NULL, model TEXT NOT NULL,
            started REAL NOT NULL, finished REAL, input_tokens INTEGER NOT NULL,
            output_tokens INTEGER NOT NULL DEFAULT 0, success INTEGER,
            background INTEGER NOT NULL DEFAULT 0, pid INTEGER NOT NULL)''')
        db.execute('CREATE INDEX IF NOT EXISTS usage_started ON usage_calls(started)')


def begin_call(tool, arguments, background=False):
    import os
    store = runtime.store()
    schema(store)
    record = (store, uuid.uuid4().hex, time.monotonic())
    with store.connect() as db:
        db.execute('INSERT INTO usage_calls(id,tool,model,started,input_tokens,background,pid) VALUES(?,?,?,?,?,?,?)',
                   (record[1], tool, runtime.config().model, time.time(),
                    0 if background else estimate_tokens({'tool': tool, 'arguments': arguments}), int(background), os.getpid()))
    return record


def finish_call(record, result, success):
    store, key, began = record
    try:
        with store.connect() as db:
            db.execute('UPDATE usage_calls SET finished=started+?,output_tokens=CASE WHEN background=1 THEN 0 ELSE ? END,success=? WHERE id=?',
                       (time.monotonic() - began, estimate_tokens(result), int(success), key))
    except Exception:
        logging.getLogger('agentbox.usage').exception('Could not persist tool usage')


def recover(store):
    schema(store)
    with store.connect() as db:
        # A stopped process has no measurable completion. Never count idle downtime.
        db.execute('UPDATE usage_calls SET finished=started,success=0 WHERE finished IS NULL')


def union_seconds(intervals):
    end, total = 0., 0.
    for start, stop in sorted(intervals):
        total += max(0., stop - max(start, end))
        end = max(end, stop)
    return round(total, 2)


def summary(store, live_pid=None):
    import psutil
    schema(store)
    with store.connect() as db:
        rows = db.execute('SELECT * FROM usage_calls ORDER BY started').fetchall()
    moment = time.time()
    live = {}
    intervals = []
    for row in rows:
        stop = row['finished']
        if stop is None:
            pid = row['pid']
            if pid not in live:
                live[pid] = pid == live_pid if live_pid is not None else psutil.pid_exists(pid)
            stop = moment if live[pid] else row['started']
        intervals.append((row['started'], stop))
    calls = [r for r in rows if not r['background']]
    utc_day = datetime.now(timezone.utc).date()
    days = [(utc_day - timedelta(days=n)).isoformat() for n in range(6, -1, -1)]
    daily = [{'date': day, 'requests': sum(datetime.fromtimestamp(r['started'], timezone.utc).date().isoformat() == day for r in calls)} for day in days]
    return dict(requests=len(calls), errors=sum(r['success'] == 0 for r in calls),
                input_tokens=sum(r['input_tokens'] for r in calls), output_tokens=sum(r['output_tokens'] for r in calls),
                active_calls=sum(r['finished'] is None and live.get(r['pid'], False) for r in rows),
                busy_seconds=union_seconds(intervals), daily=daily,
                models={model: dict(requests=sum(r['model'] == model for r in calls),
                    tokens=sum(r['input_tokens'] + r['output_tokens'] for r in calls if r['model'] == model))
                    for model in ('opus-5.5', 'sonnet-5.5')})
