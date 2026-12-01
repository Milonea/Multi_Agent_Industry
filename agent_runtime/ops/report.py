"""Status and daily reports rendered from the durable store (Korean Markdown)."""

from __future__ import annotations

import datetime

from .approvals import CATEGORY_LABELS_KO, ApprovalQueue, label
from .config import OpsConfig
from .tasks import (ACTIVE, ASSIGNED, AWAITING_APPROVAL, BLOCKED, COMPLETED, FAILED, PENDING, REVIEWING,
                    RUNNING, STATUS_LABELS_KO, TaskQueue)


def _name(config: OpsConfig, agent_id: str | None) -> str:
    agent = config.agents.get(agent_id or "")
    return agent.display_name if agent else (agent_id or "미배정")


def _line(config: OpsConfig, task: dict) -> str:
    where = f" · {task['project']}" if task.get("project") else ""
    runtime = f" · {task['runtime']}" if task.get("runtime") and task["execution"] == "orca" else ""
    mode = " · 메인 세션 처리" if task["execution"] == "main" else ""
    reason = f" — {task['failure_reason']}" if task.get("failure_reason") and task["status"] in {
        FAILED, BLOCKED, REVIEWING, ASSIGNED} else ""
    return (f"- `{task['id']}` [{STATUS_LABELS_KO[task['status']]}] {_name(config, task['agent_id'])}"
            f"{where}{runtime}{mode}: {task['title']}{reason}")


def status_report(queue: TaskQueue, approvals: ApprovalQueue, config: OpsConfig) -> str:
    open_states = {PENDING, ASSIGNED, RUNNING, BLOCKED, AWAITING_APPROVAL, REVIEWING}
    tasks = queue.list(open_states)
    running = [t for t in tasks if t["status"] in ACTIVE]
    lines = ["## 현재 업무 현황", ""]
    lines.append(f"실행 중 워커 {sum(1 for t in running if t['execution'] == 'orca')}"
                 f" / 한도 {config.limits['max_workers']}")
    if not tasks:
        lines += ["", "진행 중이거나 대기 중인 업무가 없습니다."]
    for title, states in (("실행 중", {RUNNING}), ("검토 대기 (결과 수집 필요)", {REVIEWING}),
                          ("승인 대기", {AWAITING_APPROVAL}), ("차단됨", {BLOCKED}),
                          ("배정·대기열", {ASSIGNED, PENDING})):
        group = [t for t in tasks if t["status"] in states]
        if group:
            lines += ["", f"### {title} ({len(group)})"] + [_line(config, t) for t in group]
    pending = approvals.pending()
    if pending:
        lines += ["", "### 승인 요청"]
        lines += [f"- #{a['id']} `{a['task_id']}` {label(a['category'])}: {a['reason']}"
                  for a in pending]
    return "\n".join(lines)


def daily_report(queue: TaskQueue, approvals: ApprovalQueue, config: OpsConfig, *,
                 day: datetime.date | None = None) -> str:
    day = day or datetime.datetime.now().date()
    # Local day boundary expressed in UTC.
    start_local = datetime.datetime.combine(day, datetime.time.min).astimezone()
    since = start_local.astimezone(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    touched = queue.list(since=since)
    done = [t for t in touched if t["status"] == COMPLETED and (t.get("finished_at") or "") >= since]
    failed = [t for t in touched if t["status"] == FAILED]
    open_tasks = queue.list({PENDING, ASSIGNED, RUNNING, BLOCKED, REVIEWING, AWAITING_APPROVAL})
    lines = [f"# 일일 업무 보고 — {day.isoformat()}", ""]
    lines += [f"완료 {len(done)} · 실패 {len(failed)} · 진행/대기 {len(open_tasks)} · "
              f"승인 대기 {len(approvals.pending())}", ""]

    lines.append("## 오늘 완료한 업무")
    lines += [_line(config, t) for t in done] or ["- 없음"]

    lines += ["", "## 학생(에이전트)별 활동"]
    by_agent: dict[str, list[dict]] = {}
    for task in touched:
        by_agent.setdefault(task["agent_id"] or "미배정", []).append(task)
    if not by_agent:
        lines.append("- 활동 없음")
    for agent_id, items in sorted(by_agent.items()):
        counts: dict[str, int] = {}
        for item in items:
            counts[STATUS_LABELS_KO[item["status"]]] = counts.get(STATUS_LABELS_KO[item["status"]], 0) + 1
        lines.append(f"- {_name(config, agent_id)}: " + ", ".join(f"{k} {v}" for k, v in counts.items()))

    projects = sorted({t["project"] for t in done if t.get("project")})
    lines += ["", "## 수정된 프로젝트"] + ([f"- {p}" for p in projects] or ["- 없음"])

    lines += ["", "## 커밋 및 PR"]
    links = [(t, a) for t in touched for a in (t.get("artifacts") or [])
             if isinstance(a, dict) and a.get("kind") in {"commit", "pr", "merge"}]
    lines += [f"- {a['kind']}: {a.get('ref')} (`{t['id']}`)" for t, a in links] or ["- 기록된 커밋·PR 없음"]

    lines += ["", "## 테스트·검증 결과"]
    checks = [(t, a) for t in touched for a in (t.get("artifacts") or [])
              if isinstance(a, dict) and a.get("kind") == "validation"]
    for task in done:
        result = task.get("result") or {}
        if isinstance(result, dict) and result.get("status"):
            checks.append((task, {"ref": f"delegation-result status={result['status']}"}))
    lines += [f"- `{t['id']}`: {a.get('ref')}" for t, a in checks] or ["- 기록된 검증 결과 없음"]

    lines += ["", "## 미해결 문제"]
    issues = failed + [t for t in open_tasks if t["status"] in {BLOCKED}]
    lines += [_line(config, t) for t in issues] or ["- 없음"]

    lines += ["", "## 확인이 필요한 사항"]
    needs = [f"- 승인 #{a['id']} `{a['task_id']}`: {label(a['category'])}"
             for a in approvals.pending()]
    needs += [f"- `{t['id']}` 결과 수집 필요: `mai finish {t['id']} --report <보고서>`"
              for t in open_tasks if t["status"] == REVIEWING]
    lines += needs or ["- 없음"]

    lines += ["", "## 다음 작업 권장 사항"]
    recs = []
    if failed:
        recs.append("- 실패 업무의 원인을 확인하고 `mai retry <id>`로 재시도하세요.")
    queued = [t for t in open_tasks if t["status"] in {PENDING, ASSIGNED} and t["execution"] == "orca"]
    if queued:
        recs.append(f"- 대기열 업무 {len(queued)}건: 워커 여유가 생기면 `mai tick`이 순서대로 실행합니다.")
    main = [t for t in open_tasks if t["execution"] == "main" and t["status"] in {ASSIGNED, RUNNING}]
    if main:
        recs.append(f"- 메인 세션 처리 업무 {len(main)}건이 남아 있습니다.")
    lines += recs or ["- 특이 사항 없음"]
    lines += ["", "진행률은 측정 근거가 있는 상태 수치만 표시했습니다."]
    return "\n".join(lines)
