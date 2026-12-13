"""Thread-safe persistent tasks, artifacts, checkpoints and operation records."""
from __future__ import annotations

import json
import sqlite3
import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

_last_time = [None]
_time_guard = threading.Lock()


def now() -> str:
    """Strictly increasing UTC timestamps. The Windows clock advances in ~15.6 ms steps, so two
    records written in one step would otherwise compare equal (an operation saved right after a
    check looked older than it). Fixed microsecond width keeps string order equal to time order."""
    with _time_guard:
        current = datetime.now(timezone.utc)
        if _last_time[0] is not None and current <= _last_time[0]:
            current = _last_time[0] + timedelta(microseconds=1)
        _last_time[0] = current
    return current.isoformat(timespec="microseconds")


class ToolFailure(Exception):
    def __init__(self, code: str, message: str, retryable: bool = False, **details):
        super().__init__(message)
        self.code, self.retryable, self.details = code, retryable, details


class StateStore:
    def __init__(self, directory: Path):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.path = self.directory / "state.sqlite3"
        self.lock = threading.RLock()
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("""CREATE TABLE IF NOT EXISTS records (
                kind TEXT NOT NULL, id TEXT NOT NULL, created TEXT NOT NULL,
                updated TEXT NOT NULL, task_id TEXT NOT NULL DEFAULT '',
                payload TEXT NOT NULL, PRIMARY KEY(kind,id))""")
            db.execute("CREATE INDEX IF NOT EXISTS records_task ON records(kind,task_id,created)")

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        try:
            with db:
                yield db
        finally:
            db.close()

    def put(self, kind: str, payload: dict, record_id: str = "", task_id: str = "") -> dict:
        record_id = record_id or uuid.uuid4().hex
        with self.lock, self.connect() as db:
            row = db.execute("SELECT created FROM records WHERE kind=? AND id=?", (kind, record_id)).fetchone()
            created = row["created"] if row else now()
            result = dict(payload, id=record_id, created_at=created, updated_at=now(), task_id=task_id)
            db.execute("""INSERT INTO records VALUES (?,?,?,?,?,?)
                ON CONFLICT(kind,id) DO UPDATE SET updated=excluded.updated,
                task_id=excluded.task_id,payload=excluded.payload""",
                (kind, record_id, created, result["updated_at"], task_id, json.dumps(result, ensure_ascii=False)))
        return result

    def get(self, kind: str, record_id: str) -> dict:
        with self.connect() as db:
            row = db.execute("SELECT payload FROM records WHERE kind=? AND id=?", (kind, record_id)).fetchone()
        if not row:
            raise ToolFailure("not_found", f"{kind}: запись {record_id} не найдена")
        return json.loads(row["payload"])

    def mutate(self, kind: str, record_id: str, callback, expected_revision: int | None = None) -> dict:
        """Apply a read/modify/write under a SQLite write transaction, across processes."""
        with self.lock, self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT payload FROM records WHERE kind=? AND id=?", (kind, record_id)).fetchone()
            if row is None:
                raise ToolFailure("not_found", f"{kind}: запись {record_id} не найдена")
            record = json.loads(row["payload"])
            revision = record.get("revision", 0)
            if expected_revision is not None and expected_revision != revision:
                raise ToolFailure("context_changed", "Контекст обновился; перечитайте его перед записью",
                                  current_revision=revision)
            result = callback(record)
            result.update(id=record_id, created_at=record["created_at"], updated_at=now(),
                          task_id=record["task_id"], revision=revision + 1)
            db.execute("UPDATE records SET updated=?,payload=? WHERE kind=? AND id=?",
                       (result["updated_at"], json.dumps(result, ensure_ascii=False), kind, record_id))
            return result

    def delete(self, kind: str, record_id: str):
        with self.lock, self.connect() as db:
            db.execute("DELETE FROM records WHERE kind=? AND id=?", (kind,record_id))

    def interrupt_unfinished_jobs(self):
        """Recover every unfinished job, including ones older than the list limit."""
        timestamp = now()
        message = "Приложение перезапущено. Операция не повторяется автоматически."
        with self.lock, self.connect() as db:
            db.execute("""UPDATE records SET updated=?, payload=json_set(payload,
                '$.status','interrupted', '$.error',?, '$.message',?, '$.updated_at',?)
                WHERE kind='job' AND json_extract(payload,'$.status') IN ('queued','running','cancelling')""",
                (timestamp, message, message, timestamp))

    def list(self, kind: str, task_id: str = "", limit: int = 100, order_updated: bool = False) -> list[dict]:
        query = "SELECT payload FROM records WHERE kind=?"
        params = [kind]
        if task_id:
            query += " AND task_id=?"
            params.append(task_id)
        query += (" ORDER BY updated DESC,id DESC LIMIT ?" if order_updated else " ORDER BY created DESC,id DESC LIMIT ?")
        params.append(max(1, min(limit, 500)))
        with self.connect() as db:
            rows = db.execute(query, params).fetchall()
        return [json.loads(row["payload"]) for row in rows]
