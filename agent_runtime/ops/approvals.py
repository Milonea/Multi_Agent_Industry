"""Approval queue. Only the listed high-risk categories wait for the user; a pending
approval blocks its own task (and dependants), never the rest of the queue."""

from __future__ import annotations

from .store import Store, StoreError, now_iso
from .tasks import AWAITING_APPROVAL, CANCELLED, PENDING, TaskQueue

CATEGORY_LABELS_KO = {
    "payment": "실제 금전 결제",
    "subscription": "유료 서비스 추가 구독",
    "delete_data": "사용자 데이터·중요 파일 삭제",
    "publish_private": "개인 정보 외부 공개·비공개 저장소 공개 전환",
    "credentials": "자격 증명 변경",
    "external_message": "승인되지 않은 외부 메시지 발송",
    "force_discard": "사용자 변경사항 강제 제거",
}


def label(category: str) -> str:
    """Korean label for one category or a comma-joined set."""

    return ", ".join(CATEGORY_LABELS_KO.get(part, part) for part in category.split(",") if part)


def detect_categories(text: str, keywords: dict[str, list[str]]) -> list[str]:
    lowered = text.lower()
    return [category for category, words in keywords.items() if any(w.lower() in lowered for w in words)]


class ApprovalQueue:
    def __init__(self, store: Store, queue: TaskQueue):
        self.store, self.queue = store, queue

    def request(self, task_id: str, category: str, reason: str) -> int:
        task = self.queue.get(task_id)
        if task is None:
            raise StoreError("unknown task")
        with self.store.tx() as conn:
            cursor = conn.execute("INSERT INTO approvals(task_id, category, reason, created_at) VALUES (?,?,?,?)",
                                  (task_id, category, reason, now_iso()))
            self.store.event(task_id, "approval_requested", {"category": category})
        if task["status"] != AWAITING_APPROVAL:
            self.queue.transition(task_id, AWAITING_APPROVAL)
        return cursor.lastrowid

    def pending(self) -> list[dict]:
        return [dict(r) for r in self.store.conn.execute(
            "SELECT * FROM approvals WHERE status='pending' ORDER BY id")]

    def all(self, since: str | None = None) -> list[dict]:
        query, params = "SELECT * FROM approvals", []
        if since:
            query += " WHERE created_at>=? OR decided_at>=?"
            params = [since, since]
        return [dict(r) for r in self.store.conn.execute(query + " ORDER BY id", params)]

    def decide(self, approval_id: int, approved: bool, note: str | None = None) -> dict:
        row = self.store.conn.execute("SELECT * FROM approvals WHERE id=?", (approval_id,)).fetchone()
        if row is None or row["status"] != "pending":
            raise StoreError("no pending approval with this id")
        with self.store.tx() as conn:
            conn.execute("UPDATE approvals SET status=?, decided_at=?, note=? WHERE id=?",
                         ("approved" if approved else "rejected", now_iso(), note, approval_id))
            self.store.event(row["task_id"], "approval_decided", {"approved": approved, "category": row["category"]})
        remaining = self.store.conn.execute(
            "SELECT COUNT(*) FROM approvals WHERE task_id=? AND status='pending'", (row["task_id"],)).fetchone()[0]
        task = self.queue.get(row["task_id"])
        if not approved:
            if task["status"] == AWAITING_APPROVAL:
                self.queue.transition(task["id"], CANCELLED, failure_reason="사용자가 승인을 거부함")
        elif remaining == 0 and task["status"] == AWAITING_APPROVAL:
            self.queue.transition(task["id"], PENDING)
        return self.queue.get(row["task_id"])
