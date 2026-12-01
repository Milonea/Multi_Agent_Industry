"""`python -m agent_runtime mai ...` — the single user-facing operations entrypoint.

The MAI main session (Claude Code or Codex opened in this repository) calls these
commands; the user only talks to the main session.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
from pathlib import Path
import sys
import time

from .approvals import CATEGORY_LABELS_KO, ApprovalQueue, label
from .config import OpsConfigError, load_config
from .dispatcher import plan_request
from .memory import SCOPES, Memory
from .report import daily_report, status_report
from .scheduler import OrcaExecutor, Scheduler
from .store import Store, StoreError, write_private_text
from .tasks import (ASSIGNED, AWAITING_APPROVAL, BLOCKED, CANCELLED, COMPLETED, FAILED, PENDING, REVIEWING,
                    RUNNING, STATUS_LABELS_KO, TaskQueue)


class Context:
    def __init__(self, args):
        from ..orca_dispatch import load_registry
        self.registry = load_registry()
        self.config = load_config(self.registry, Path(args.ops_config) if getattr(args, "ops_config", None) else None)
        self.store = Store()
        self.queue = TaskQueue(self.store)
        self.approvals = ApprovalQueue(self.store, self.queue)
        self.memory = Memory(self.store.directory)
        self.executor = OrcaExecutor(self.store.directory, getattr(args, "orca", None))
        self.scheduler = Scheduler(self.store, self.queue, self.config, self.executor, self.memory)
        self.overlay_projects, self.orca_projects = self._projects()

    def _projects(self):
        from ..delegation_contract import ROOT
        from ..project_overlay import ProjectOverlayError, load_project_overlay
        try:
            overlay = load_project_overlay(self.registry, repo_root=ROOT)
        except ProjectOverlayError:
            return {}, set()
        orca = {pid for pid, p in overlay.projects.items()
                if p.status == "active" and p.runtime is not None and p.runtime.provider == "orca"}
        return dict(overlay.projects), orca


def _emit(args, text: str, payload) -> None:
    if getattr(args, "json", False):
        print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    else:
        print(text)


def _key(text: str, agent_id: str, project: str | None, index: int) -> str:
    day = datetime.datetime.now().strftime("%Y%m%d")
    raw = "|".join([day, " ".join(text.split()), agent_id, project or "", str(index)])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def cmd_ask(ctx: Context, args) -> int:
    text = args.text if args.text != "-" else sys.stdin.read()
    plan = plan_request(text, ctx.config, orca_projects=ctx.orca_projects,
                        known_projects=set(ctx.overlay_projects), default_project=args.project)
    if plan.intent == "status" or plan.intent == "plan_today":
        return cmd_status(ctx, args)
    if plan.intent == "daily_report":
        args.date = None
        return cmd_report(ctx, args)
    if plan.intent == "approvals":
        return cmd_approvals(ctx, args)
    if plan.intent == "unknown":
        _emit(args, "업무를 해석하지 못했습니다. 담당자나 업무를 조금 더 구체적으로 말씀해 주세요.\n" + "\n".join(plan.notes),
              {"intent": "unknown", "notes": plan.notes})
        return 1
    if args.dry_run:
        payload = {"intent": plan.intent, "tasks": [vars(t) for t in plan.tasks], "notes": plan.notes}
        _emit(args, json.dumps(payload, ensure_ascii=False, indent=2), payload)
        return 0
    created = []
    for index, spec in enumerate(plan.tasks):
        depends = [created[i]["id"] for i in spec.depends_on_index if i < len(created)]
        task = ctx.queue.create(
            title=spec.title, objective=spec.objective, agent_id=spec.agent_id, role=spec.role, project=spec.project,
            runtime=spec.runtime, execution=spec.execution, depends_on=depends,
            max_retries=ctx.config.limits["max_retries"], priority=args.priority,
            idempotency_key=_key(text, spec.agent_id, spec.project, index), source_text=text[:2000])
        if spec.approval_categories and task["status"] == PENDING:
            joined = ",".join(spec.approval_categories)
            ctx.approvals.request(task["id"], joined, f"요청 문구에 '{label(joined)}' 항목이 포함됨")
            task = ctx.queue.get(task["id"])
        created.append(task)
    tick = ctx.scheduler.tick() if args.tick else None
    lines = [f"업무 {len(created)}건을 접수했습니다."]
    for task in created:
        task = ctx.queue.get(task["id"])
        agent = ctx.config.agents.get(task["agent_id"])
        mode = "Orca 워커" if task["execution"] == "orca" else "메인 세션"
        lines.append(f"- `{task['id']}` → {agent.display_name if agent else task['agent_id']} ({task['role']}, {mode}"
                     f"{', ' + task['runtime'] if task['execution'] == 'orca' else ''}"
                     f"{', ' + task['project'] if task['project'] else ''}) [{STATUS_LABELS_KO[task['status']]}]")
    lines += [f"- 참고: {note}" for note in plan.notes]
    if any(t["execution"] == "main" for t in created):
        lines.append("메인 세션 처리 업무는 이 세션에서 직접 수행한 뒤 `mai complete <id> --summary ...`로 기록합니다.")
    _emit(args, "\n".join(lines), {"tasks": [ctx.queue.get(t["id"]) for t in created], "notes": plan.notes, "tick": tick})
    return 0


def cmd_submit(ctx: Context, args) -> int:
    agent = ctx.config.agents.get(args.agent)
    if agent is None:
        raise StoreError("unknown agent; see `mai agents`")
    objective = Path(args.objective_file).read_text(encoding="utf-8") if args.objective_file else args.objective
    project = args.project
    execution = args.execution or ("orca" if project in ctx.orca_projects and not agent.main_session else "main")
    task = ctx.queue.create(title=args.title or objective.strip().splitlines()[0][:80], objective=objective,
                            agent_id=agent.agent_id, role=args.role or agent.role, project=project,
                            runtime=args.runtime or ctx.config.runtime_for(agent), execution=execution,
                            depends_on=args.depends_on or [], priority=args.priority,
                            max_retries=ctx.config.limits["max_retries"], idempotency_key=args.idempotency_key)
    if args.require_approval:
        ctx.approvals.request(task["id"], ",".join(args.require_approval), "명시적 승인 요청")
    _emit(args, f"`{task['id']}` 접수 ({agent.display_name}, {execution})", ctx.queue.get(task["id"]))
    return 0


def cmd_status(ctx: Context, args) -> int:
    text = status_report(ctx.queue, ctx.approvals, ctx.config)
    _emit(args, text, {"open": ctx.queue.list({PENDING, ASSIGNED, RUNNING, BLOCKED, AWAITING_APPROVAL, REVIEWING}),
                       "approvals": ctx.approvals.pending()})
    return 0


def cmd_report(ctx: Context, args) -> int:
    day = datetime.date.fromisoformat(args.date) if getattr(args, "date", None) else None
    text = daily_report(ctx.queue, ctx.approvals, ctx.config, day=day)
    if getattr(args, "save", False):
        directory = ctx.store.directory / "reports"
        directory.mkdir(mode=0o700, exist_ok=True)
        path = directory / f"daily-{(day or datetime.date.today()).isoformat()}.md"
        write_private_text(path, text)
        text += f"\n\n(저장됨: {path})"
    _emit(args, text, {"markdown": text})
    return 0


def cmd_tick(ctx: Context, args) -> int:
    summary = ctx.scheduler.tick(reconcile=getattr(args, "reconcile", False))
    _emit(args, json.dumps(summary, ensure_ascii=False, indent=2), summary)
    return 0


def cmd_run(ctx: Context, args) -> int:
    """Long-running loop for launchd. Each tick is independent; state lives in SQLite."""

    lock = ctx.store.directory / "run.lock"
    try:
        fd = os.open(lock, os.O_CREAT | os.O_RDWR, 0o600)
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (BlockingIOError, OSError, ImportError):
        print("다른 mai run 프로세스가 이미 실행 중입니다.", file=sys.stderr)
        return 1
    ticks = 0
    while True:
        try:
            summary = ctx.scheduler.tick()
            if any(summary[k] for k in ("started", "settled", "retried", "failed", "blocked")):
                print(json.dumps(summary, ensure_ascii=False), flush=True)
        except Exception as exc:  # keep the daemon alive; launchd restarts on exit anyway
            ctx.store.event(None, "tick_error", {"error": type(exc).__name__})
            print(f"tick error: {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        ticks += 1
        if args.max_ticks and ticks >= args.max_ticks:
            return 0
        time.sleep(args.interval)


def cmd_finish(ctx: Context, args) -> int:
    task = ctx.scheduler.finish(args.task_id, args.report)
    _emit(args, f"`{task['id']}` → {STATUS_LABELS_KO[task['status']]}"
          + (f" ({task['failure_reason']})" if task["status"] != COMPLETED and task.get("failure_reason") else ""), task)
    return 0 if task["status"] == COMPLETED else 1


def _artifacts(values: list[str] | None) -> list[dict]:
    out = []
    for value in values or []:
        kind, _, ref = value.partition("=")
        if not ref:
            raise StoreError("artifact must look like kind=ref (commit=..., pr=..., validation=..., file=...)")
        out.append({"kind": kind.strip(), "ref": ref.strip()})
    return out


def cmd_artifact(ctx: Context, args) -> int:
    """Record evidence produced after a task's worker finished (for example the coordinator's PR and merge)."""

    task = ctx.queue.get(args.task_id)
    if task is None:
        raise StoreError("unknown task")
    task = ctx.queue.add_artifacts(task["id"], _artifacts(args.artifact))
    _emit(args, f"`{task['id']}` 기록 {len(args.artifact)}건 추가", task)
    return 0


def cmd_claim(ctx: Context, args) -> int:
    task = ctx.queue.get(args.task_id)
    if task is None or task["status"] not in {ASSIGNED, PENDING}:
        raise StoreError("task is not assignable")
    if task["status"] == PENDING:
        ctx.queue.transition(task["id"], ASSIGNED)
    task = ctx.queue.transition(task["id"], RUNNING)
    _emit(args, f"`{task['id']}` 메인 세션에서 처리 시작", task)
    return 0


def cmd_complete(ctx: Context, args) -> int:
    task = ctx.queue.get(args.task_id)
    if task is None:
        raise StoreError("unknown task")
    if task["execution"] == "orca" and not args.force_manual:
        raise StoreError("Orca tasks are completed with `mai finish --report`; use --force-manual only after review")
    if task["status"] in {PENDING, ASSIGNED}:
        task = ctx.queue.transition(task["id"], ASSIGNED) if task["status"] == PENDING else task
    if args.artifact:
        ctx.queue.add_artifacts(task["id"], _artifacts(args.artifact))
    task = ctx.queue.transition(task["id"], COMPLETED, result={"summary": args.summary, "status": "completed"})
    if args.summary:
        ctx.scheduler.record_learning(task, args.summary)
    _emit(args, f"`{task['id']}` 완료로 기록했습니다.", task)
    return 0


def cmd_fail(ctx: Context, args) -> int:
    task = ctx.queue.get(args.task_id)
    if task is None:
        raise StoreError("unknown task")
    if task["status"] in {PENDING, AWAITING_APPROVAL}:
        ctx.queue.transition(task["id"], ASSIGNED)
    if args.retry:
        task = ctx.queue.schedule_retry(task["id"], args.reason, ctx.config.limits["backoff_seconds"])
    else:
        task = ctx.queue.transition(task["id"], FAILED, failure_reason=args.reason)
    _emit(args, f"`{task['id']}` → {STATUS_LABELS_KO[task['status']]}", task)
    return 0


def cmd_retry(ctx: Context, args) -> int:
    task = ctx.queue.get(args.task_id)
    if task is None or task["status"] not in {FAILED, BLOCKED, REVIEWING}:
        raise StoreError("only failed, blocked or reviewing tasks can be retried")
    if task["status"] == FAILED:
        ctx.queue.transition(task["id"], PENDING, failure_reason=None, max_retries=task["attempts"] + ctx.config.limits["max_retries"])
        task = ctx.queue.transition(task["id"], ASSIGNED, next_attempt_at=None, dispatch_id=None, delegate_task_id=None)
    else:
        task = ctx.queue.transition(task["id"], ASSIGNED, failure_reason=None, next_attempt_at=None, dispatch_id=None,
                                    delegate_task_id=None,
                                    max_retries=max(task["max_retries"], task["attempts"] + 1))
    _emit(args, f"`{task['id']}` 재시도 대기열에 넣었습니다.", task)
    return 0


def cmd_cancel(ctx: Context, args) -> int:
    task = ctx.queue.transition(args.task_id, CANCELLED, failure_reason=args.reason or "사용자 취소")
    _emit(args, f"`{task['id']}` 취소", task)
    return 0


def cmd_show(ctx: Context, args) -> int:
    task = ctx.queue.get(args.task_id)
    if task is None:
        raise StoreError("unknown task")
    payload = dict(task, events=ctx.store.events(task_id=args.task_id, limit=50))
    print(json.dumps(payload, ensure_ascii=False, indent=2, default=str))
    return 0


def cmd_approvals(ctx: Context, args) -> int:
    pending = ctx.approvals.pending()
    text = "승인 대기 항목이 없습니다." if not pending else "\n".join(
        f"- #{a['id']} `{a['task_id']}` {label(a['category'])}: {a['reason']}"
        for a in pending)
    _emit(args, text, pending)
    return 0


def cmd_decide(ctx: Context, args) -> int:
    task = ctx.approvals.decide(args.approval_id, args.command == "approve", args.note)
    _emit(args, f"`{task['id']}` → {STATUS_LABELS_KO[task['status']]}", task)
    return 0


def cmd_agents(ctx: Context, args) -> int:
    rows = []
    for agent in ctx.config.agents.values():
        rows.append({"agent_id": agent.agent_id, "display_name": agent.display_name, "role": agent.role,
                     "default_runtime": ctx.config.runtime_for(agent), "enabled": agent.enabled,
                     "max_concurrent": agent.max_concurrent, "projects": list(agent.projects),
                     "skills": list(agent.skills), "main_session": agent.main_session,
                     "history": ctx.store.conn.execute(
                         "SELECT COUNT(*) FROM tasks WHERE agent_id=? AND status='completed'",
                         (agent.agent_id,)).fetchone()[0]})
    text = f"설정 출처: {ctx.config.source}\n" + "\n".join(
        f"- {r['display_name']} (`{r['agent_id']}`) {r['role']} · {r['default_runtime']}"
        f"{' · 메인' if r['main_session'] else ''}{'' if r['enabled'] else ' · 비활성'} · 완료 {r['history']}" for r in rows)
    _emit(args, text, rows)
    return 0


def cmd_projects(ctx: Context, args) -> int:
    rows = []
    for pid, project in sorted(ctx.overlay_projects.items()):
        ops = ctx.config.projects.get(pid)
        rows.append({"project": pid, "status": project.status, "owner": project.owner_agent_id,
                     "orca": pid in ctx.orca_projects, "orca_repo_id_set": bool(ops and ops.orca_repo_id),
                     "aliases": list(ops.aliases) if ops else []})
    text = "\n".join(f"- {r['project']} [{r['status']}] 담당 {r['owner']} · "
                     f"{'Orca 실행 가능' if r['orca'] and r['orca_repo_id_set'] else 'Orca 미설정'}" for r in rows) \
        or "등록된 프로젝트가 없습니다. `python -m agent_runtime init-project-overlay`로 시작하세요."
    _emit(args, text, rows)
    return 0


def cmd_memory(ctx: Context, args) -> int:
    if args.memory_command == "add":
        entry = ctx.memory.add(args.scope, args.key or "default", args.text, kind=args.kind)
        _emit(args, "기억을 저장했습니다.", entry)
    else:
        entries = ctx.memory.select(args.query, agent_id=args.agent, project=args.project, limit=args.limit)
        _emit(args, Memory.as_context(entries) or "관련 기억이 없습니다.", entries)
    return 0


def cmd_doctor(ctx: Context, args) -> int:
    orca = getattr(args, "orca", None) or os.environ.get("ORCA_CLI_COMMAND")
    checks = {
        "ops_dir": str(ctx.store.directory),
        "ops_config": ctx.config.source,
        "agents": len(ctx.config.agents),
        "overlay_projects": len(ctx.overlay_projects),
        "orca_projects": len(ctx.orca_projects),
        "orca_projects_missing_repo_id": sorted(p for p in ctx.orca_projects
                                                if not (ctx.config.projects.get(p) and ctx.config.projects[p].orca_repo_id)),
        "orca_cli": "configured" if orca and Path(orca).is_absolute() and Path(orca).is_file() else "missing",
        "max_workers": ctx.config.limits["max_workers"],
    }
    _emit(args, json.dumps(checks, ensure_ascii=False, indent=2), checks)
    return 0


def add_parser(commands) -> None:
    mai = commands.add_parser("mai", help="MAI operations: queue, dispatch, approvals, memory, reports")
    mai.add_argument("--ops-config", help="Private ops-config.json path (default: user config directory)")
    mai.add_argument("--orca", help="Absolute path of the Orca executable (default: ORCA_CLI_COMMAND)")
    mai.add_argument("--json", action="store_true", help="Machine-readable output")
    sub = mai.add_subparsers(dest="mai_command", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="Machine-readable output")
    original = sub.add_parser
    sub.add_parser = lambda *a, **k: original(*a, parents=[common], **k)

    ask = sub.add_parser("ask", help="자연어 업무 지시 (\"-\"이면 stdin)")
    ask.add_argument("text")
    ask.add_argument("--project", help="기본 프로젝트")
    ask.add_argument("--priority", type=int, default=50)
    ask.add_argument("--dry-run", action="store_true")
    ask.add_argument("--tick", action="store_true", help="접수 직후 스케줄러를 한 번 실행")
    ask.set_defaults(handler=cmd_ask)

    submit = sub.add_parser("submit", help="구조화된 업무 등록")
    submit.add_argument("--agent", required=True)
    group = submit.add_mutually_exclusive_group(required=True)
    group.add_argument("--objective")
    group.add_argument("--objective-file")
    for name in ("title", "project", "role", "idempotency-key"):
        submit.add_argument("--" + name)
    submit.add_argument("--runtime", choices=("claude", "codex"))
    submit.add_argument("--execution", choices=("orca", "main"))
    submit.add_argument("--depends-on", nargs="*")
    submit.add_argument("--priority", type=int, default=50)
    submit.add_argument("--require-approval", nargs="*", choices=sorted(CATEGORY_LABELS_KO))
    submit.set_defaults(handler=cmd_submit)

    sub.add_parser("status", help="현재 업무 현황").set_defaults(handler=cmd_status)
    report = sub.add_parser("report", help="일일 종합 보고")
    report.add_argument("--date", help="YYYY-MM-DD (기본: 오늘)")
    report.add_argument("--save", action="store_true", help="개인 ops 디렉터리에 Markdown 저장")
    report.set_defaults(handler=cmd_report)
    tick = sub.add_parser("tick", help="스케줄러 1회 실행 (Orca 세션 안에서)")
    tick.add_argument("--reconcile", action="store_true",
                      help="실행 중 워커를 worker-show로 한 번 조회해 상태를 맞춤 (세션 재개용, 반복 금지)")
    tick.set_defaults(handler=cmd_tick)
    run = sub.add_parser("run", help="상시 실행 루프 (launchd용)")
    run.add_argument("--interval", type=int, default=60)
    run.add_argument("--max-ticks", type=int, default=0)
    run.set_defaults(handler=cmd_run)

    finish = sub.add_parser("finish", help="Orca 워커 결과 수집")
    finish.add_argument("task_id")
    finish.add_argument("--report", required=True)
    finish.set_defaults(handler=cmd_finish)
    artifact = sub.add_parser("artifact", help="업무 증거 추가 (커밋·PR·병합·검증)")
    artifact.add_argument("task_id")
    artifact.add_argument("--artifact", action="append", required=True,
                          help="kind=ref (commit=, pr=, merge=, validation=, file=)")
    artifact.set_defaults(handler=cmd_artifact)
    claim = sub.add_parser("claim", help="메인 세션 업무 처리 시작")
    claim.add_argument("task_id")
    claim.set_defaults(handler=cmd_claim)
    complete = sub.add_parser("complete", help="메인 세션 업무 완료 기록")
    complete.add_argument("task_id")
    complete.add_argument("--summary", required=True)
    complete.add_argument("--artifact", action="append", help="kind=ref (commit=, pr=, merge=, validation=, file=)")
    complete.add_argument("--force-manual", action="store_true")
    complete.set_defaults(handler=cmd_complete)
    fail = sub.add_parser("fail", help="업무 실패 기록")
    fail.add_argument("task_id")
    fail.add_argument("--reason", required=True)
    fail.add_argument("--retry", action="store_true", help="재시도 정책에 따라 다시 대기열에 넣기")
    fail.set_defaults(handler=cmd_fail)
    retry = sub.add_parser("retry")
    retry.add_argument("task_id")
    retry.set_defaults(handler=cmd_retry)
    cancel = sub.add_parser("cancel")
    cancel.add_argument("task_id")
    cancel.add_argument("--reason")
    cancel.set_defaults(handler=cmd_cancel)
    show = sub.add_parser("show", help="업무 상세와 이벤트")
    show.add_argument("task_id")
    show.set_defaults(handler=cmd_show)

    sub.add_parser("approvals", help="승인 대기 목록").set_defaults(handler=cmd_approvals)
    for name in ("approve", "reject"):
        decide = sub.add_parser(name)
        decide.add_argument("approval_id", type=int)
        decide.add_argument("--note")
        decide.set_defaults(handler=cmd_decide, command=name)

    sub.add_parser("agents", help="에이전트 목록").set_defaults(handler=cmd_agents)
    sub.add_parser("projects", help="프로젝트 목록").set_defaults(handler=cmd_projects)
    sub.add_parser("doctor", help="운영 환경 점검").set_defaults(handler=cmd_doctor)

    memory = sub.add_parser("memory", help="계층형 기억")
    msub = memory.add_subparsers(dest="memory_command", required=True)
    original_m = msub.add_parser
    msub.add_parser = lambda *a, **k: original_m(*a, parents=[common], **k)
    add = msub.add_parser("add")
    add.add_argument("--scope", required=True, choices=SCOPES)
    add.add_argument("--key")
    add.add_argument("--kind", default="note", choices=("note", "decision", "rule", "fix", "outcome"))
    add.add_argument("text")
    search = msub.add_parser("search")
    search.add_argument("query")
    search.add_argument("--agent")
    search.add_argument("--project")
    search.add_argument("--limit", type=int, default=8)
    for parser in (memory, add, search):
        parser.set_defaults(handler=cmd_memory)
    mai.set_defaults(run=run_mai)


def run_mai(args) -> int:
    try:
        ctx = Context(args)
        try:
            return args.handler(ctx, args)
        finally:
            ctx.store.close()
    except (StoreError, OpsConfigError) as exc:
        print(f"MAI 거부: {exc}", file=sys.stderr)
        return 1
