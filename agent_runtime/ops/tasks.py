"""Persistent task queue: states, transitions, dependencies, retries and checkpoints."""

from __future__ import annotations

import datetime
import json
import re

from .store import Store, StoreError, now_iso

PENDING, PLANNING, ASSIGNED, RUNNING = "pending", "planning", "assigned", "running"
BLOCKED, AWAITING_APPROVAL, REVIEWING = "blocked", "awaiting_approval", "reviewing"
COMPLETED, FAILED, CANCELLED = "completed", "failed", "cancelled"
STATES = (PENDING, PLANNING, ASSIGNED, RUNNING, BLOCKED, AWAITING_APPROVAL, REVIEWING, COMPLETED, FAILED, CANCELLED)
TERMINAL = {COMPLETED, FAILED, CANCELLED}
ACTIVE = {RUNNING}

# Allowed transitions. Anything not listed is refused, which keeps resumed runs from
# re-running finished work (no duplicate commits / PRs / dispatches).
TRANSITIONS = {
    PENDING: {PLANNING, ASSIGNED, AWAITING_APPROVAL, BLOCKED, CANCELLED},
    PLANNING: {PENDING, ASSIGNED, BLOCKED, CANCELLED},
    ASSIGNED: {RUNNING, PENDING, BLOCKED, AWAITING_APPROVAL, CANCELLED, COMPLETED, FAILED, REVIEWING},
    RUNNING: {REVIEWING, COMPLETED, FAILED, BLOCKED, ASSIGNED, CANCELLED},
    BLOCKED: {PENDING, ASSIGNED, CANCELLED, FAILED},
    AWAITING_APPROVAL: {PENDING, ASSIGNED, CANCELLED},
    REVIEWING: {COMPLETED, FAILED, ASSIGNED, BLOCKED, CANCELLED},
    COMPLETED: set(),
    FAILED: {PENDING},  # manual retry only
    CANCELLED: set(),
}

STATUS_LABELS_KO = {
    PENDING: "대기", PLANNING: "계획 중", ASSIGNED: "배정됨", RUNNING: "실행 중", BLOCKED: "차단됨",
    AWAITING_APPROVAL: "승인 대기", REVIEWING: "검토 중", COMPLETED: "완료", FAILED: "실패", CANCELLED: "취소",
}

_JSON_FIELDS = ("depends_on", "checkpoint", "artifacts", "result")


def _row(row) -> dict | None:
    if row is None:
        return None
    task = dict(row)
    for key in _JSON_FIELDS:
        if task.get(key) is not None:
            try:
                task[key] = json.loads(task[key])
            except (TypeError, json.JSONDecodeError):
                pass
    return task


def _slug(text: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "-", text.lower()).strip("-")[:24]
    return slug or "task"


def new_task_id(store: Store, hint: str) -> str:
    day = datetime.datetime.now().strftime("%Y%m%d")
    base = f"{day}-{_slug(hint)}"
    count = store.conn.execute("SELECT COUNT(*) FROM tasks WHERE id LIKE ?", (base + "%",)).fetchone()[0]
    return f"{base}-{count + 1}"


class TaskQueue:
    def __init__(self, store: Store):
        self.store = store

    def create(self, *, title: str, objective: str, agent_id: str | None = None, role: str | None = None,
               project: str | None = None, runtime: str | None = None, execution: str = "orca",
               priority: int = 50, depends_on: list[str] | None = None, parent_id: str | None = None,
               max_retries: int = 3, idempotency_key: str | None = None, source_text: str | None = None,
               status: str = PENDING) -> dict:
        if execution not in {"orca", "main"}:
            raise StoreError("execution must be orca or main")
        if not objective.strip():
            raise StoreError("objective is required")
        if idempotency_key:
            existing = self.store.conn.execute("SELECT * FROM tasks WHERE idempotency_key=?",
                                               (idempotency_key,)).fetchone()
            if existing is not None:
                return _row(existing)
        for dep in depends_on or []:
            if self.get(dep) is None:
                raise StoreError(f"unknown dependency {dep}")
        task_id = new_task_id(self.store, agent_id or role or title)
        stamp = now_iso()
        with self.store.tx() as conn:
            conn.execute(
                "INSERT INTO tasks(id,title,objective,status,priority,agent_id,role,project,runtime,execution,"
                "parent_id,depends_on,max_retries,idempotency_key,source_text,created_at,updated_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (task_id, title[:200], objective, status, int(priority), agent_id, role, project, runtime, execution,
                 parent_id, json.dumps(depends_on or []), max_retries, idempotency_key, source_text, stamp, stamp))
            self.store.event(task_id, "created", {"status": status, "agent_id": agent_id, "project": project})
        return self.get(task_id)

    def get(self, task_id: str) -> dict | None:
        return _row(self.store.conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone())

    def list(self, statuses: set[str] | None = None, *, since: str | None = None) -> list[dict]:
        query, params = "SELECT * FROM tasks WHERE 1=1", []
        if statuses:
            query += f" AND status IN ({','.join('?' * len(statuses))})"
            params += sorted(statuses)
        if since:
            query += " AND updated_at>=?"
            params.append(since)
        query += " ORDER BY priority DESC, created_at ASC"
        return [_row(r) for r in self.store.conn.execute(query, params)]

    def transition(self, task_id: str, status: str, **fields) -> dict:
        if status not in STATES:
            raise StoreError("unknown status")
        task = self.get(task_id)
        if task is None:
            raise StoreError("unknown task")
        if status != task["status"] and status not in TRANSITIONS[task["status"]]:
            raise StoreError(f"transition {task['status']} -> {status} is not allowed")
        stamp = now_iso()
        updates = dict(fields, status=status, updated_at=stamp)
        if status == RUNNING and not task.get("started_at"):
            updates["started_at"] = stamp
        if status in TERMINAL:
            updates["finished_at"] = stamp
        for key in _JSON_FIELDS:
            if key in updates and not isinstance(updates[key], str) and updates[key] is not None:
                updates[key] = json.dumps(updates[key], ensure_ascii=False)
        assignments = ", ".join(f"{key}=?" for key in updates)
        with self.store.tx() as conn:
            conn.execute(f"UPDATE tasks SET {assignments} WHERE id=?", (*updates.values(), task_id))
            detail = {"from": task["status"], "to": status}
            for key in ("failure_reason", "dispatch_id", "delegate_task_id", "runtime"):
                if fields.get(key):
                    detail[key] = fields[key]
            self.store.event(task_id, "status", detail)
        return self.get(task_id)

    def update(self, task_id: str, **fields) -> dict:
        task = self.get(task_id)
        if task is None:
            raise StoreError("unknown task")
        return self.transition(task_id, task["status"], **fields)

    def checkpoint(self, task_id: str, **values) -> dict:
        task = self.get(task_id)
        merged = dict(task.get("checkpoint") or {}, **values)
        return self.update(task_id, checkpoint=merged)

    def add_artifacts(self, task_id: str, artifacts: list[dict]) -> dict:
        task = self.get(task_id)
        return self.update(task_id, artifacts=list(task.get("artifacts") or []) + artifacts)

    def dependencies_met(self, task: dict) -> bool | None:
        """True when all deps completed, False when waiting, None when a dep failed/cancelled."""

        for dep_id in task.get("depends_on") or []:
            dep = self.get(dep_id)
            if dep is None or dep["status"] in {FAILED, CANCELLED}:
                return None
            if dep["status"] != COMPLETED:
                return False
        return True

    def schedule_retry(self, task_id: str, reason: str, backoff: list[int]) -> dict:
        task = self.get(task_id)
        attempts = task["attempts"]
        if attempts >= task["max_retries"]:
            return self.transition(task_id, FAILED, failure_reason=f"{reason} (재시도 한도 {task['max_retries']}회 도달)")
        delay = backoff[min(attempts - 1, len(backoff) - 1)] if attempts > 0 else backoff[0]
        when = (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(seconds=delay)) \
            .strftime("%Y-%m-%dT%H:%M:%SZ")
        return self.transition(task_id, ASSIGNED, failure_reason=reason, next_attempt_at=when,
                               dispatch_id=None, delegate_task_id=None)
