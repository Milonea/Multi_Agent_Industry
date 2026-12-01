"""Operations configuration: agents (persona-agnostic), projects, limits and runtime policy.

The public framework ships only generic defaults. Personal agent names, aliases and
project bindings live in a private ``ops-config.json`` outside the repository
(``MULTI_AGENT_INDUSTRY_OPS_CONFIG`` or the platform config directory).
Adding an agent means adding an entry there; no framework code changes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
from typing import Any

from ..project_overlay import RUNTIME_AGENT_KINDS

ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")

DEFAULT_LIMITS = {
    "max_workers": 2,
    "max_retries": 3,
    "backoff_seconds": [60, 300, 900],
    "per_project_writers": 1,
}
DEFAULT_RUNTIME_POLICY = {
    "default": "claude",
    "by_role": {"architect": "codex", "validator": "codex", "reviewer": "codex"},
    "fallback": {"claude": "codex", "codex": "claude"},
}
DEFAULT_APPROVAL_KEYWORDS = {
    "payment": ["결제", "구매", "payment", "purchase"],
    "subscription": ["구독", "subscribe", "유료 플랜"],
    "delete_data": ["삭제", "지워", "rm -rf", "delete"],
    "publish_private": ["공개 전환", "public으로", "make public", "개인정보 공개"],
    "credentials": ["자격 증명", "비밀번호 변경", "토큰 변경", "credential", "api 키 교체"],
    "external_message": ["메일 보내", "이메일 발송", "메시지 발송", "dm 보내"],
    "force_discard": ["강제", "force push", "reset --hard", "변경사항 버려"],
}
# Generic keyword → registry role rules. Personal configs can add more.
DEFAULT_SKILL_RULES = [
    {"role": "implementer", "keywords": ["구현", "개발", "기능", "버그", "수정", "업데이트", "리팩터", "fix", "implement", "update"]},
    {"role": "validator", "keywords": ["검증", "테스트", "qa", "test", "확인해"]},
    {"role": "reviewer", "keywords": ["리뷰", "코드 리뷰", "보안", "review", "security"]},
    {"role": "researcher", "keywords": ["조사", "리서치", "수집", "모니터링", "찾아", "research"]},
    {"role": "documentation_specialist", "keywords": ["문서", "정리", "기록", "데이터베이스", "docs"]},
    {"role": "architect", "keywords": ["설계", "계획", "아키텍처", "우선순위", "plan"]},
    {"role": "release_manager", "keywords": ["릴리스", "배포 준비", "release"]},
]


class OpsConfigError(ValueError):
    """Configuration refusal; messages never contain private file contents."""


@dataclass(frozen=True)
class OpsAgent:
    agent_id: str
    role: str
    display_name: str
    aliases: tuple[str, ...] = ()
    skills: tuple[str, ...] = ()
    persona_profile: str | None = None
    default_runtime: str | None = None
    fallback_runtime: str | None = None
    projects: tuple[str, ...] = ("*",)
    enabled: bool = True
    max_concurrent: int = 1
    main_session: bool = False

    def can_access(self, project: str | None) -> bool:
        return project is None or "*" in self.projects or project in self.projects

    def names(self) -> list[str]:
        return [n for n in (self.agent_id, self.display_name, *self.aliases) if n]


@dataclass(frozen=True)
class OpsProject:
    project_id: str
    aliases: tuple[str, ...] = ()
    orca_repo_id: str | None = None
    auto_commit: bool = True
    auto_push: bool = True
    auto_merge: bool = True
    serialize_writes: bool = True


@dataclass
class OpsConfig:
    limits: dict = field(default_factory=lambda: dict(DEFAULT_LIMITS))
    runtime_policy: dict = field(default_factory=lambda: json.loads(json.dumps(DEFAULT_RUNTIME_POLICY)))
    agents: dict[str, OpsAgent] = field(default_factory=dict)
    projects: dict[str, OpsProject] = field(default_factory=dict)
    approval_keywords: dict[str, list[str]] = field(default_factory=lambda: dict(DEFAULT_APPROVAL_KEYWORDS))
    skill_rules: list[dict] = field(default_factory=lambda: list(DEFAULT_SKILL_RULES))
    main_agents: tuple[str, ...] = ()
    source: str = "defaults"

    def runtime_for(self, agent: OpsAgent, attempt: int = 1) -> str:
        primary = agent.default_runtime or self.runtime_policy.get("by_role", {}).get(agent.role) \
            or self.runtime_policy.get("default", "claude")
        if attempt <= 1:
            return primary
        fallback = agent.fallback_runtime or self.runtime_policy.get("fallback", {}).get(primary) or primary
        # Alternate between primary and fallback on later attempts.
        return fallback if attempt % 2 == 0 else primary

    def enabled_agents(self) -> list[OpsAgent]:
        return [a for a in self.agents.values() if a.enabled]


def _str_tuple(value: Any, label: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        raise OpsConfigError(f"{label} must be a list of non-empty strings")
    return tuple(v.strip() for v in value)


def _runtime(value: Any, label: str) -> str | None:
    if value is None:
        return None
    if value not in RUNTIME_AGENT_KINDS:
        raise OpsConfigError(f"{label} must be one of {list(RUNTIME_AGENT_KINDS)}")
    return value


def _profile_id(value: Any) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"[a-z][a-z0-9._-]{1,63}", value):
        raise OpsConfigError("persona_profile must be a persona profile id")
    return value


def default_config_path() -> Path:
    from ..private_files import configured_private_path
    return configured_private_path("MULTI_AGENT_INDUSTRY_OPS_CONFIG", "ops-config.json",
                                   label="ops config", error=OpsConfigError)


def agents_from_registry(registry) -> dict[str, OpsAgent]:
    """Fallback agents: one per registry agent, named by its id (no persona)."""

    return {a.agent_id: OpsAgent(agent_id=a.agent_id, role=a.role, display_name=a.agent_id,
                                 main_session=a.role == "coordinator")
            for a in registry.agents.values()}


def parse_config(raw: Any, registry, *, source: str = "file") -> OpsConfig:
    if not isinstance(raw, dict) or raw.get("schema_version") != "1.0":
        raise OpsConfigError("ops config must be an object with schema_version 1.0")
    allowed = {"schema_version", "limits", "runtime_policy", "agents", "projects", "approval_keywords",
               "skill_rules", "main_agents"}
    if set(raw) - allowed:
        raise OpsConfigError("ops config has unknown top-level fields")
    config = OpsConfig(source=source)
    limits = raw.get("limits", {})
    if not isinstance(limits, dict) or set(limits) - set(DEFAULT_LIMITS):
        raise OpsConfigError("limits has unknown fields")
    config.limits.update(limits)
    for key in ("max_workers", "max_retries", "per_project_writers"):
        if not isinstance(config.limits[key], int) or not 0 <= config.limits[key] <= 64:
            raise OpsConfigError(f"limits.{key} must be an integer 0..64")
    backoff = config.limits["backoff_seconds"]
    if not isinstance(backoff, list) or not backoff or not all(isinstance(v, int) and v >= 0 for v in backoff):
        raise OpsConfigError("limits.backoff_seconds must be a non-empty list of integers")
    policy = raw.get("runtime_policy")
    if policy is not None:
        if not isinstance(policy, dict) or set(policy) - {"default", "by_role", "fallback"}:
            raise OpsConfigError("runtime_policy has unknown fields")
        if "default" in policy:
            config.runtime_policy["default"] = _runtime(policy["default"], "runtime_policy.default")
        for key in ("by_role", "fallback"):
            if key in policy:
                if not isinstance(policy[key], dict):
                    raise OpsConfigError(f"runtime_policy.{key} must be an object")
                for name, value in policy[key].items():
                    _runtime(value, f"runtime_policy.{key}")
                config.runtime_policy[key] = dict(policy[key])
    agents = raw.get("agents") or {}
    if not isinstance(agents, dict):
        raise OpsConfigError("agents must be an object")
    roles = {a.role for a in registry.agents.values()}
    agent_fields = {"display_name", "aliases", "role", "skills", "persona_profile", "default_runtime",
                    "fallback_runtime", "projects", "enabled", "max_concurrent", "main_session"}
    for agent_id, spec in agents.items():
        if not ID_RE.match(agent_id) or not isinstance(spec, dict) or set(spec) - agent_fields:
            raise OpsConfigError("agent entries need a lowercase id and known fields only")
        role = spec.get("role")
        if role not in roles:
            raise OpsConfigError("agent role must be a role registered in the Agent Registry")
        max_concurrent = spec.get("max_concurrent", 1)
        if not isinstance(max_concurrent, int) or not 1 <= max_concurrent <= 8:
            raise OpsConfigError("agent max_concurrent must be 1..8")
        config.agents[agent_id] = OpsAgent(
            agent_id=agent_id, role=role,
            display_name=spec.get("display_name") or agent_id,
            aliases=_str_tuple(spec.get("aliases"), "aliases"),
            skills=_str_tuple(spec.get("skills"), "skills"),
            persona_profile=_profile_id(spec.get("persona_profile")),
            default_runtime=_runtime(spec.get("default_runtime"), "default_runtime"),
            fallback_runtime=_runtime(spec.get("fallback_runtime"), "fallback_runtime"),
            projects=_str_tuple(spec.get("projects"), "projects") or ("*",),
            enabled=bool(spec.get("enabled", True)), max_concurrent=max_concurrent,
            main_session=bool(spec.get("main_session", False)))
    if not config.agents:
        config.agents = agents_from_registry(registry)
    projects = raw.get("projects") or {}
    if not isinstance(projects, dict):
        raise OpsConfigError("projects must be an object")
    for project_id, spec in projects.items():
        if not isinstance(spec, dict) or set(spec) - {"aliases", "orca_repo_id", "auto_commit", "auto_push",
                                                       "auto_merge", "serialize_writes"}:
            raise OpsConfigError("project entries have unknown fields")
        repo_id = spec.get("orca_repo_id")
        if repo_id is not None and not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", str(repo_id)):
            raise OpsConfigError("orca_repo_id has an invalid format")
        config.projects[project_id] = OpsProject(
            project_id=project_id, aliases=_str_tuple(spec.get("aliases"), "project aliases"),
            orca_repo_id=repo_id, auto_commit=bool(spec.get("auto_commit", True)),
            auto_push=bool(spec.get("auto_push", True)), auto_merge=bool(spec.get("auto_merge", True)),
            serialize_writes=bool(spec.get("serialize_writes", True)))
    if "approval_keywords" in raw:
        value = raw["approval_keywords"]
        if not isinstance(value, dict):
            raise OpsConfigError("approval_keywords must be an object")
        for key, words in value.items():
            config.approval_keywords[key] = list(_str_tuple(words, "approval keywords"))
    if "skill_rules" in raw:
        rules = raw["skill_rules"]
        if not isinstance(rules, list):
            raise OpsConfigError("skill_rules must be a list")
        for rule in rules:
            if not isinstance(rule, dict) or rule.get("role") not in roles:
                raise OpsConfigError("skill rule needs a registered role")
            _str_tuple(rule.get("keywords"), "skill rule keywords")
        config.skill_rules = list(rules) + list(DEFAULT_SKILL_RULES)
    config.main_agents = _str_tuple(raw.get("main_agents"), "main_agents")
    for agent_id in config.main_agents:
        if agent_id not in config.agents:
            raise OpsConfigError("main_agents must reference configured agents")
    return config


def load_config(registry, path: Path | None = None) -> OpsConfig:
    """Load the private ops config; fall back to generic defaults when absent."""

    target = Path(path) if path else default_config_path()
    if not target.exists():
        config = OpsConfig(source="defaults")
        config.agents = agents_from_registry(registry)
        return config
    from ..private_files import read_private_json
    from ..delegation_contract import ROOT
    if os.environ.get("MULTI_AGENT_INDUSTRY_OPS_ALLOW_REPO_CONFIG") == "1":
        raw = json.loads(target.read_text(encoding="utf-8"))  # tests / examples only
    else:
        raw = read_private_json(target, repo_root=ROOT, label="ops config", error=OpsConfigError)
    return parse_config(raw, registry, source="file")
