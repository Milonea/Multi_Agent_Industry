"""Layered local memory: user, org, agent, project and task scopes (JSONL files).

Workers receive only a small, relevance-ranked selection, never the whole store.
Files live under ``<ops dir>/memory/<scope>/<key>.jsonl`` with owner-only permissions.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re

from .store import StoreError, now_iso

SCOPES = ("user", "org", "agent", "project", "task")
_KEY_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
_TOKEN_RE = re.compile(r"[0-9A-Za-z가-힣]{2,}")
MAX_ENTRY_CHARS = 2000


def _tokens(text: str) -> set[str]:
    return {t.lower() for t in _TOKEN_RE.findall(text or "")}


class Memory:
    def __init__(self, ops_dir: Path):
        self.root = Path(ops_dir) / "memory"

    def _file(self, scope: str, key: str) -> Path:
        if scope not in SCOPES:
            raise StoreError(f"memory scope must be one of {SCOPES}")
        key = key if scope not in {"user", "org"} else (key or "default")
        if not _KEY_RE.match(key):
            raise StoreError("memory key has an invalid format")
        return self.root / scope / f"{key}.jsonl"

    def add(self, scope: str, key: str, text: str, *, kind: str = "note", tags: list[str] | None = None,
            task_id: str | None = None) -> dict:
        text = text.strip()
        if not text:
            raise StoreError("memory text is empty")
        entry = {"at": now_iso(), "kind": kind, "text": text[:MAX_ENTRY_CHARS], "tags": tags or [],
                 "task_id": task_id}
        path = self._file(scope, key)
        self.root.mkdir(mode=0o700, exist_ok=True)  # every level private, not only the leaf
        path.parent.mkdir(mode=0o700, exist_ok=True)
        new = not path.exists()
        with path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
        if new and os.name == "posix":
            os.chmod(path, 0o600)
        return entry

    def entries(self, scope: str, key: str) -> list[dict]:
        path = self._file(scope, key)
        if not path.exists():
            return []
        out = []
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                continue
        return out

    def select(self, query: str, *, agent_id: str | None = None, project: str | None = None,
               task_id: str | None = None, limit: int = 8, max_chars: int = 3000) -> list[dict]:
        """Rank entries from the relevant layers by token overlap + recency; cap size."""

        layers = [("user", "default"), ("org", "default")]
        if agent_id:
            layers.append(("agent", agent_id))
        if project:
            layers.append(("project", project))
        if task_id:
            layers.append(("task", task_id))
        wanted = _tokens(query)
        scored = []
        for scope, key in layers:
            entries = self.entries(scope, key)
            for index, entry in enumerate(entries):
                overlap = len(wanted & _tokens(entry["text"] + " " + " ".join(entry.get("tags", []))))
                pinned = entry.get("kind") in {"decision", "rule"}
                if overlap == 0 and not pinned and scope != "task":
                    continue
                recency = index / max(len(entries), 1)
                scored.append((overlap * 2 + pinned * 10 + recency, dict(entry, scope=scope, key=key)))
        scored.sort(key=lambda item: item[0], reverse=True)
        picked, used = [], 0
        for _, entry in scored:
            if len(picked) >= limit or used + len(entry["text"]) > max_chars:
                continue
            picked.append(entry)
            used += len(entry["text"])
        return picked

    @staticmethod
    def as_context(entries: list[dict]) -> str:
        if not entries:
            return ""
        lines = ["Relevant memory (selected, not exhaustive):"]
        lines += [f"- [{e['scope']}/{e['kind']}] {e['text']}" for e in entries]
        return "\n".join(lines)
