"""Durable local store for the task queue, approvals and events (SQLite, stdlib only).

The database lives outside every repository in ``<private config>/ops/ops.db``
(override: ``MULTI_AGENT_INDUSTRY_OPS_DIR``). Each state change is one committed
transaction, so a crash, Orca restart or reboot never loses queue state.
"""

from __future__ import annotations

import datetime
import json
import os
from pathlib import Path
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    objective TEXT NOT NULL,
    status TEXT NOT NULL,
    priority INTEGER NOT NULL DEFAULT 50,
    agent_id TEXT,
    role TEXT,
    project TEXT,
    runtime TEXT,
    execution TEXT NOT NULL DEFAULT 'orca',
    parent_id TEXT,
    depends_on TEXT NOT NULL DEFAULT '[]',
    attempts INTEGER NOT NULL DEFAULT 0,
    max_retries INTEGER NOT NULL DEFAULT 3,
    next_attempt_at TEXT,
    delegate_task_id TEXT,
    dispatch_id TEXT,
    result TEXT,
    failure_reason TEXT,
    checkpoint TEXT NOT NULL DEFAULT '{}',
    artifacts TEXT NOT NULL DEFAULT '[]',
    idempotency_key TEXT UNIQUE,
    source_text TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT
);
CREATE TABLE IF NOT EXISTS events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT,
    at TEXT NOT NULL,
    kind TEXT NOT NULL,
    detail TEXT NOT NULL DEFAULT '{}'
);
CREATE TABLE IF NOT EXISTS approvals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    category TEXT NOT NULL,
    reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TEXT NOT NULL,
    decided_at TEXT,
    note TEXT
);
CREATE INDEX IF NOT EXISTS tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS events_task ON events(task_id);
"""


class StoreError(ValueError):
    pass


def now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ops_directory() -> Path:
    configured = os.environ.get("MULTI_AGENT_INDUSTRY_OPS_DIR")
    if configured:
        path = Path(configured).expanduser()
        if not path.is_absolute():
            raise StoreError("MULTI_AGENT_INDUSTRY_OPS_DIR must be an absolute path")
        return path
    from ..private_files import user_config_directory
    return user_config_directory() / "ops"


def _ensure_private_dir(path: Path) -> None:
    from ..delegation_contract import ROOT
    from ..path_identity import is_within
    resolved = path.resolve()
    if is_within(resolved, ROOT.resolve()):
        raise StoreError("ops data must live outside the Multi Agent Industry checkout")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "posix":
        os.chmod(path, 0o700)


def write_private_text(path: Path, text: str) -> None:
    """Write a file readable only by the owner (0600), also when it already exists."""

    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(text)
    if os.name == "posix":
        os.chmod(path, 0o600)


class Store:
    def __init__(self, directory: Path | None = None):
        self.directory = Path(directory) if directory else ops_directory()
        _ensure_private_dir(self.directory)
        self.path = self.directory / "ops.db"
        existed = self.path.exists()
        self.conn = sqlite3.connect(str(self.path), timeout=30, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=30000")
        self.conn.executescript(SCHEMA)
        if not existed and os.name == "posix":
            os.chmod(self.path, 0o600)

    def close(self) -> None:
        self.conn.close()

    # -- low level -------------------------------------------------------
    def tx(self):
        return _Tx(self.conn)

    def event(self, task_id: str | None, kind: str, detail: dict | None = None) -> None:
        self.conn.execute("INSERT INTO events(task_id, at, kind, detail) VALUES (?,?,?,?)",
                          (task_id, now_iso(), kind, json.dumps(detail or {}, ensure_ascii=False)))

    def events(self, task_id: str | None = None, since: str | None = None, limit: int = 500) -> list[dict]:
        query, params = "SELECT * FROM events WHERE 1=1", []
        if task_id:
            query += " AND task_id=?"
            params.append(task_id)
        if since:
            query += " AND at>=?"
            params.append(since)
        query += " ORDER BY seq DESC LIMIT ?"
        params.append(limit)
        return [dict(r, detail=json.loads(r["detail"])) for r in self.conn.execute(query, params)]


class _Tx:
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        self.conn.execute("BEGIN IMMEDIATE")
        return self.conn

    def __exit__(self, exc_type, exc, tb):
        self.conn.execute("ROLLBACK" if exc_type else "COMMIT")
        return False
