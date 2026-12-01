"""Queue scheduler: dependency gating, concurrency limits, Orca start/poll, retry and recovery.

Execution goes through an ``Executor``. ``OrcaExecutor`` reuses the existing
``delegate start / status / finish`` implementation (allow-listed local Orca
subcommands only). Tests use a fake executor; a passing fake run is never reported as
a real Orca integration.
"""

from __future__ import annotations

import argparse
import datetime
from pathlib import Path

from .config import OpsConfig
from .memory import Memory
from .store import Store, StoreError, now_iso
from .tasks import (ASSIGNED, BLOCKED, COMPLETED, FAILED, PENDING, REVIEWING, RUNNING, TaskQueue)


class Executor:
    name = "abstract"

    def start(self, task: dict, objective: str, attempt: int, runtime: str, orca_repo_id: str | None) -> dict:
        raise NotImplementedError

    def poll(self, task: dict) -> dict:
        raise NotImplementedError

    def finish(self, task: dict, report_path: str) -> dict:
        raise NotImplementedError


class OrcaExecutor(Executor):
    """Real Orca worker execution via agent_runtime.orca_delegate."""

    name = "orca"

    def __init__(self, ops_dir: Path, orca: str | None = None):
        self.ops_dir = Path(ops_dir)
        self.orca = orca

    def start(self, task, objective, attempt, runtime, orca_repo_id):
        from ..orca_delegate import DelegateError, start
        directory = self.ops_dir / "tasks" / task["id"]
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        objective_file = directory / f"objective-a{attempt}.txt"
        objective_file.write_text(objective, encoding="utf-8")
        delegate_task_id = f"{task['id']}-a{attempt}"
        args = argparse.Namespace(project=task["project"], role=task["role"], objective_file=str(objective_file),
                                  task_id=delegate_task_id, agent=None, runtime_agent=runtime,
                                  orca_repo_id=orca_repo_id, orca=self.orca, execute=True, output_dir=None)
        try:
            output = start(args)
        except DelegateError as exc:
            message = str(exc)
            return {"ok": False, "reason": message, "unknown": "unknown" in message,
                    "delegate_task_id": delegate_task_id}
        except ValueError as exc:  # plan refusals (project rules, overlay) are not retryable
            return {"ok": False, "reason": str(exc), "unknown": False, "fatal": True,
                    "delegate_task_id": delegate_task_id}
        return {"ok": True, "dispatch_id": output.get("dispatch_id"), "delegate_task_id": delegate_task_id}

    def poll(self, task):
        from ..orca_delegate import DelegateError, status
        try:
            output = status(argparse.Namespace(task_id=task["delegate_task_id"], offline=False, orca=self.orca))
        except DelegateError as exc:
            return {"available": False, "reason": str(exc)}
        entry = (output.get("runs") or [{}])[0]
        facts = entry.get("orca_facts") or {}
        return {"available": output.get("orca") != "unavailable", "settled": bool(facts.get("settled")),
                "outcome": facts.get("outcome"), "liveness": facts.get("liveness"), "state": entry.get("state"),
                "reason": entry.get("reason")}

    def finish(self, task, report_path):
        from ..orca_delegate import finish
        return finish(argparse.Namespace(task_id=task["delegate_task_id"], request=None, dispatch=None,
                                         report=report_path, orca=self.orca, cleanup="auto"))


def _now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def _due(task: dict) -> bool:
    when = task.get("next_attempt_at")
    if not when:
        return True
    return datetime.datetime.strptime(when, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc) <= _now()


class Scheduler:
    def __init__(self, store: Store, queue: TaskQueue, config: OpsConfig, executor: Executor, memory: Memory):
        self.store, self.queue, self.config, self.executor, self.memory = store, queue, config, executor, memory

    # -- helpers ---------------------------------------------------------
    def _running(self) -> list[dict]:
        return [t for t in self.queue.list({RUNNING}) if t["execution"] == "orca"]

    def capacity(self) -> int:
        return max(0, self.config.limits["max_workers"] - len(self._running()))

    def _blocked_by_limits(self, task: dict, running: list[dict]) -> str | None:
        if len(running) >= self.config.limits["max_workers"]:
            return "동시 워커 한도"
        agent = self.config.agents.get(task["agent_id"])
        if agent and sum(1 for t in running if t["agent_id"] == agent.agent_id) >= agent.max_concurrent:
            return "에이전트 동시 실행 한도"
        project = self.config.projects.get(task["project"] or "")
        serialize = project.serialize_writes if project else True
        same = sum(1 for t in running if t["project"] == task["project"])
        if task["project"] and serialize and same >= max(1, self.config.limits["per_project_writers"]):
            return "같은 프로젝트 작업 순차 실행"
        return None

    def _objective(self, task: dict) -> str:
        memories = self.memory.select(task["objective"], agent_id=task["agent_id"], project=task["project"],
                                      task_id=task["id"])
        parts = [task["objective"]]
        context = Memory.as_context(memories)
        if context:
            parts.append(context)
        checkpoint = task.get("checkpoint") or {}
        if checkpoint.get("resume_note"):
            parts.append("Resume note from previous attempt: " + str(checkpoint["resume_note"]))
        return "\n\n".join(parts)

    # -- main loop -------------------------------------------------------
    def tick(self) -> dict:
        summary = {"at": now_iso(), "started": [], "settled": [], "retried": [], "blocked": [], "queued": [],
                   "failed": [], "orca_unavailable": False}
        self._poll_running(summary)
        self._promote_pending(summary)
        self._start_assigned(summary)
        self.store.event(None, "tick", {k: v for k, v in summary.items() if v and k != "at"})
        return summary

    def _poll_running(self, summary: dict) -> None:
        for task in self._running():
            if not task.get("delegate_task_id"):
                # Crash between state change and start record: never guess; ask a human.
                self.queue.transition(task["id"], BLOCKED, failure_reason="실행 기록 없음: Orca worker-list 확인 필요")
                summary["blocked"].append(task["id"])
                continue
            state = self.executor.poll(task)
            if not state.get("available", True):
                summary["orca_unavailable"] = True
                continue
            if not state.get("settled"):
                continue
            if state.get("outcome") == "succeeded":
                self.queue.transition(task["id"], REVIEWING)
                self.queue.checkpoint(task["id"], settled_at=now_iso(), outcome="succeeded")
                summary["settled"].append(task["id"])
            else:
                reason = f"워커 실패 (outcome={state.get('outcome')})"
                updated = self.queue.schedule_retry(task["id"], reason, self.config.limits["backoff_seconds"])
                (summary["failed"] if updated["status"] == FAILED else summary["retried"]).append(task["id"])

    def _promote_pending(self, summary: dict) -> None:
        for task in self.queue.list({PENDING, BLOCKED}):
            if task["status"] == BLOCKED and not (task.get("failure_reason") or "").startswith("의존"):
                continue  # only dependency blocks are lifted automatically
            met = self.queue.dependencies_met(task)
            if met is None:
                if task["status"] != BLOCKED:
                    self.queue.transition(task["id"], BLOCKED, failure_reason="의존 업무가 실패하거나 취소됨")
                    summary["blocked"].append(task["id"])
            elif met:
                self.queue.transition(task["id"], ASSIGNED, failure_reason=None)

    def _start_assigned(self, summary: dict) -> None:
        for task in self.queue.list({ASSIGNED}):
            if task["execution"] != "orca" or not _due(task):
                continue
            running = self._running()
            limit = self._blocked_by_limits(task, running)
            if limit:
                summary["queued"].append({"task": task["id"], "reason": limit})
                continue
            project = self.config.projects.get(task["project"] or "")
            repo_id = project.orca_repo_id if project else None
            attempt = task["attempts"] + 1
            agent = self.config.agents.get(task["agent_id"])
            runtime = self.config.runtime_for(agent, attempt) if agent and attempt > 1 else task["runtime"]
            # Mark running first with the planned delegate id so a crash mid-start is detectable.
            delegate_task_id = f"{task['id']}-a{attempt}"
            self.queue.transition(task["id"], RUNNING, attempts=attempt, runtime=runtime,
                                  delegate_task_id=delegate_task_id, next_attempt_at=None)
            result = self.executor.start(self.queue.get(task["id"]), self._objective(task), attempt, runtime, repo_id)
            if result.get("ok"):
                self.queue.update(task["id"], dispatch_id=result.get("dispatch_id"),
                                  delegate_task_id=result.get("delegate_task_id", delegate_task_id))
                summary["started"].append(task["id"])
            elif result.get("unknown"):
                self.queue.transition(task["id"], BLOCKED, failure_reason="시작 결과 불명: " + result["reason"])
                summary["blocked"].append(task["id"])
            elif result.get("fatal"):
                self.queue.transition(task["id"], FAILED, failure_reason=result["reason"])
                summary["failed"].append(task["id"])
            else:
                updated = self.queue.schedule_retry(task["id"], result.get("reason", "start failed"),
                                                    self.config.limits["backoff_seconds"])
                (summary["failed"] if updated["status"] == FAILED else summary["retried"]).append(task["id"])

    # -- completion ------------------------------------------------------
    def finish(self, task_id: str, report_path: str) -> dict:
        task = self.queue.get(task_id)
        if task is None or task["status"] not in {REVIEWING, RUNNING}:
            raise StoreError("task is not waiting for a result")
        output = self.executor.finish(task, report_path)
        result = {"accepted": output.get("accepted"), "status": (output.get("result") or {}).get("status"),
                  "reason": output.get("reason"), "cleanup": output.get("cleanup")}
        if output.get("accepted"):
            if task["status"] == RUNNING:
                self.queue.transition(task_id, REVIEWING)
            self.queue.transition(task_id, COMPLETED, result=result)
            summary = (output.get("result") or {}).get("summary")
            if summary:
                self.record_learning(task, str(summary))
        else:
            self.queue.update(task_id, result=result, failure_reason=output.get("reason") or "결과가 수락되지 않음")
        return self.queue.get(task_id)

    def record_learning(self, task: dict, text: str, kind: str = "outcome") -> None:
        if task.get("agent_id"):
            self.memory.add("agent", task["agent_id"], text, kind=kind, task_id=task["id"])
        if task.get("project"):
            self.memory.add("project", task["project"], text, kind=kind, task_id=task["id"])
