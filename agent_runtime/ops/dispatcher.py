"""Deterministic natural-language dispatcher.

The main session (an LLM) may also submit structured tasks directly; this parser is
the cheap, predictable path for everyday Korean/English instructions such as
"데브에게 트래커 앱을 업데이트하라고 해줘". It never calls a model.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re

from .approvals import detect_categories
from .config import OpsAgent, OpsConfig

QUERY_PATTERNS = {
    "status": ["무슨 일", "진행 상황", "진행상황", "지금 상태", "현재 상태", "뭐 하고", "뭘 하고", "status", "what are"],
    "daily_report": ["완료된 업무", "오늘 완료", "일일 보고", "데일리", "daily report", "보고해줘", "보고해 줘"],
    "plan_today": ["오늘 처리해야", "오늘 할 일", "오늘 해야", "today's tasks", "plan today"],
    "approvals": ["승인 대기", "승인할 것", "승인 필요", "pending approval"],
}
_SPLIT_RE = re.compile(r"\n+|;|(?:\s+그리고\s+)|(?:\s+또한?\s+)|(?<=[.!?。])\s+|(?:,\s*(?=[^,]{0,20}에게))")
_VERIFY_ROLES = {"validator", "reviewer"}


@dataclass
class TaskSpec:
    title: str
    objective: str
    agent_id: str
    role: str
    project: str | None
    runtime: str
    execution: str  # "orca" or "main"
    approval_categories: list[str] = field(default_factory=list)
    depends_on_index: list[int] = field(default_factory=list)
    explicit_agent: bool = False


@dataclass
class DispatchPlan:
    intent: str  # "tasks" | "status" | "daily_report" | "plan_today" | "approvals" | "unknown"
    tasks: list[TaskSpec] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def classify_query(text: str) -> str | None:
    lowered = text.lower()
    for intent in ("daily_report", "approvals", "plan_today", "status"):
        if any(p.lower() in lowered for p in QUERY_PATTERNS[intent]):
            return intent
    return None


def split_clauses(text: str) -> list[str]:
    parts = [p.strip(" ,.\t") for p in _SPLIT_RE.split(text) if p and p.strip(" ,.\t")]
    return parts or [text.strip()]


def _find_agents(clause: str, config: OpsConfig) -> list[OpsAgent]:
    lowered = clause.lower()
    hits = []
    for agent in config.enabled_agents():
        for name in sorted(agent.names(), key=len, reverse=True):
            position = lowered.find(name.lower())
            if position >= 0 and (len(name) >= 2):
                hits.append((position, agent))
                break
    hits.sort(key=lambda item: item[0])
    seen, ordered = set(), []
    for _, agent in hits:
        if agent.agent_id not in seen:
            seen.add(agent.agent_id)
            ordered.append(agent)
    return ordered


def _find_project(clause: str, config: OpsConfig, known_projects: set[str]) -> str | None:
    lowered = clause.lower()
    candidates = []
    for project_id in known_projects:
        names = [project_id, project_id.replace("-", " ")]
        if project_id in config.projects:
            names += list(config.projects[project_id].aliases)
        for name in names:
            if name and name.lower() in lowered:
                candidates.append((len(name), project_id))
    return max(candidates)[1] if candidates else None


def _matching_roles(clause: str, config: OpsConfig) -> list[str]:
    lowered = clause.lower()
    roles = []
    for rule in config.skill_rules:
        if any(k.lower() in lowered for k in rule["keywords"]) and rule["role"] not in roles:
            roles.append(rule["role"])
    return roles


def _skill_score(agent: OpsAgent, lowered: str) -> int:
    """Count skills present in the clause; a multi-word skill matches when every word appears
    (``기능 구현`` matches ``기능을 구현하고``)."""

    return sum(1 for skill in agent.skills if all(word in lowered for word in skill.lower().split()))


def _agent_for_role(role: str, clause: str, config: OpsConfig, project: str | None) -> OpsAgent | None:
    lowered = clause.lower()
    candidates = [a for a in config.enabled_agents() if a.role == role and a.can_access(project) and not a.main_session]
    if not candidates:
        candidates = [a for a in config.enabled_agents() if a.role == role and a.can_access(project)]
    if not candidates:
        return None
    candidates.sort(key=lambda a: -_skill_score(a, lowered))
    return candidates[0]


def _agent_by_skill(clause: str, config: OpsConfig, project: str | None) -> OpsAgent | None:
    lowered = clause.lower()
    best, best_score = None, 0
    for agent in config.enabled_agents():
        if agent.main_session or not agent.can_access(project):
            continue
        score = _skill_score(agent, lowered)
        if score > best_score:
            best, best_score = agent, score
    return best


def _main_agent(config: OpsConfig) -> OpsAgent | None:
    for agent_id in config.main_agents:
        if agent_id in config.agents:
            return config.agents[agent_id]
    for agent in config.enabled_agents():
        if agent.main_session:
            return agent
    return next(iter(config.enabled_agents()), None)


def _title(clause: str) -> str:
    title = re.sub(r"\s+", " ", clause).strip()
    return title if len(title) <= 80 else title[:77] + "..."


def plan_request(text: str, config: OpsConfig, *, orca_projects: set[str], known_projects: set[str] | None = None,
                 default_project: str | None = None) -> DispatchPlan:
    """Turn one user instruction into a dispatch plan (no side effects)."""

    known = set(known_projects or set()) | set(orca_projects) | set(config.projects)
    query = classify_query(text)
    if query and not _find_agents(text, config):
        return DispatchPlan(intent=query)
    plan = DispatchPlan(intent="tasks")
    for clause in split_clauses(text):
        project = _find_project(clause, config, known) or default_project
        agents = _find_agents(clause, config)
        roles = _matching_roles(clause, config)
        explicit = bool(agents)
        specs: list[tuple[OpsAgent, str]] = []
        if agents:
            for agent in agents:
                specs.append((agent, agent.role))
        else:
            agent = _agent_by_skill(clause, config, project)
            implement = "implementer" in roles
            verify = next((r for r in roles if r in _VERIFY_ROLES), None)
            if implement and verify:
                # Cross-model collaboration: implement, then verify on the other runtime.
                for role in ("implementer", verify):
                    chosen = agent if agent is not None and agent.role == role else \
                        _agent_for_role(role, clause, config, project)
                    if chosen:
                        specs.append((chosen, role))
            elif agent is None and roles:
                chosen = _agent_for_role(roles[0], clause, config, project)
                if chosen:
                    specs.append((chosen, roles[0]))
            elif agent is not None:
                specs.append((agent, agent.role))
        if not specs:
            main = _main_agent(config)
            if main is None:
                plan.notes.append(f"담당자를 찾지 못함: {clause}")
                continue
            specs.append((main, main.role))
        approvals = detect_categories(clause, config.approval_keywords)
        first_runtime = None
        for agent, role in specs:
            if not agent.can_access(project):
                plan.notes.append(f"{agent.display_name}은(는) 프로젝트 {project}에 접근 권한이 없어 메인 세션이 처리함")
                project_for_agent = None
            else:
                project_for_agent = project
            runtime = config.runtime_for(agent)
            if first_runtime is not None and runtime == first_runtime and role in _VERIFY_ROLES:
                # Verification on the other runtime than implementation (cross-check).
                runtime = config.runtime_policy.get("fallback", {}).get(runtime, runtime)
            first_runtime = first_runtime or runtime
            execution = "orca" if project_for_agent in orca_projects and not agent.main_session else "main"
            plan.tasks.append(TaskSpec(title=_title(clause), objective=clause, agent_id=agent.agent_id, role=role,
                                       project=project_for_agent, runtime=runtime, execution=execution,
                                       approval_categories=approvals, explicit_agent=explicit))
    # Dependencies: a verification task waits for earlier implementation tasks on the same project.
    for index, spec in enumerate(plan.tasks):
        if spec.role in _VERIFY_ROLES:
            spec.depends_on_index = [i for i, other in enumerate(plan.tasks[:index])
                                     if other.role == "implementer" and other.project == spec.project]
    if not plan.tasks:
        plan.intent = "unknown"
    return plan
