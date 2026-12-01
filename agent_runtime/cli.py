"""Local validation and setup commands for the framework configuration."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from .persona_layers import (
    PersonaSettingsError,
    initialize_personal_settings,
    load_persona_layers,
)
from .project_overlay import (
    ProjectOverlayError,
    apply_project_overlay,
    initialize_project_overlay,
    load_project_overlay,
)
from .registry import AgentRegistry, RegistryValidationError


def _registry(path: str) -> AgentRegistry:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    return AgentRegistry.from_dict(raw)


def _validate_registry(args: argparse.Namespace) -> int:
    registry = _registry(args.registry)
    print(
        json.dumps(
            {
                "status": "PASS",
                "registered_agents": len(registry.agents),
                "max_registered_agents": registry.max_registered_agents,
                "max_concurrent_agents": registry.max_concurrent_agents,
                "project_routes": len(registry.project_routes),
                "project_paths": len(registry.project_paths),
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


def _validate_personas(args: argparse.Namespace) -> int:
    registry = _registry(args.registry)
    layers = load_persona_layers(
        registry,
        global_path=Path(args.global_settings),
        personal_path=Path(args.personal_settings) if args.personal_settings else None,
        repo_root=Path.cwd().resolve(),
        include_personal=not args.global_only,
    )
    print(
        json.dumps(
            {
                "status": "PASS",
                "global_profiles": len(layers.global_settings.profiles),
                "personal_profiles": len(layers.personal_settings.profiles),
                "global_agent_assignments": len(layers.global_settings.agent_assignments),
                "global_role_assignments": len(layers.global_settings.role_assignments),
                "personal_agent_assignments": len(layers.personal_settings.agent_assignments),
                "personal_role_assignments": len(layers.personal_settings.role_assignments),
                "global_policy_rules": len((layers.global_settings.presentation_policy or {}).get("rules", [])),
                "personal_policy_rules": len((layers.personal_settings.presentation_policy or {}).get("rules", [])),
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


def _initialize_personas(args: argparse.Namespace) -> int:
    path = initialize_personal_settings(
        Path(args.personal_settings) if args.personal_settings else None,
        repo_root=Path.cwd().resolve(),
    )
    print(json.dumps({"status": "CREATED", "path": str(path)}, ensure_ascii=False))
    return 0


def _validate_project_overlay(args: argparse.Namespace) -> int:
    repo_root = Path.cwd().resolve()
    registry = _registry(args.registry)
    overlay = load_project_overlay(
        registry,
        Path(args.project_overlay) if args.project_overlay else None,
        repo_root=repo_root,
    )
    effective = apply_project_overlay(registry, overlay, base_dir=repo_root)
    # Cross-file check: overlay persona assignments must reference loaded profiles.
    load_persona_layers(
        registry,
        global_path=Path(args.global_settings),
        personal_path=Path(args.personal_settings) if args.personal_settings else None,
        repo_root=repo_root,
        project_overlay=overlay,
    )
    counts = overlay.counts()
    # Counts only: project ids, paths, repositories and runtime ids stay private.
    print(
        json.dumps(
            {
                "status": "PASS",
                "overlay_projects": len(overlay.projects),
                "active_projects": counts["active"],
                "hold_projects": counts["hold"],
                "inventory_only_projects": counts["inventory_only"],
                "effective_project_routes": len(effective.project_routes),
            },
            ensure_ascii=False,
            sort_keys=True,
        )
    )
    return 0


def _initialize_project_overlay(args: argparse.Namespace) -> int:
    path = initialize_project_overlay(
        Path(args.project_overlay) if args.project_overlay else None,
        repo_root=Path.cwd().resolve(),
    )
    print(json.dumps({"status": "CREATED", "path": str(path)}, ensure_ascii=False))
    return 0


def _use_utf8_output() -> None:
    """Emit UTF-8 regardless of the locale encoding (cp1252 on Windows pipes)."""

    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    _use_utf8_output()
    parser = argparse.ArgumentParser(prog="python -m agent_runtime")
    from . import __version__
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)
    def run(args):
        from .orca_dispatch import run as run_orca
        return run_orca(args)
    dispatch = commands.add_parser('dispatch-plan', help='Plan an Orca dispatch without executing it')
    for name in ('project', 'role', 'objective-file', 'task-id'):
        dispatch.add_argument('--' + name, required=True)
    for name in ('agent', 'output-dir', 'orca-repo-id', 'persona-profile', 'base-branch'):
        dispatch.add_argument('--' + name)
    dispatch.add_argument('--runtime-agent', help='Override the project runtime agent kind (codex or claude)')
    dispatch.set_defaults(run=run)
    def run_delegate(args):
        from .orca_delegate import run as run_delegate_command
        return run_delegate_command(args)
    delegate = commands.add_parser('delegate', help='Opt-in Orca delegation commands that query local Orca')
    delegate_commands = delegate.add_subparsers(dest='delegate_command', required=True)
    start = delegate_commands.add_parser('start', help='Plan a dispatch and, with --execute, start the worker')
    for name in ('project', 'role', 'objective-file', 'task-id'):
        start.add_argument('--' + name, required=True)
    for name in ('agent', 'runtime-agent', 'orca-repo-id', 'persona-profile', 'base-branch'):
        start.add_argument('--' + name)
    start.add_argument('--orca', help='Absolute path of the Orca executable (default: ORCA_CLI_COMMAND)')
    start.add_argument('--execute', action='store_true', help='Start the worker; without it only the plan is printed')
    start.set_defaults(run=run_delegate)
    finish = delegate_commands.add_parser('finish', help='Ingest a settled worker using the Orca dispatch record')
    finish.add_argument('--task-id', help='Task id of a run record created by delegate start')
    finish.add_argument('--request', help='delegation-request.json from dispatch-plan (without --task-id)')
    finish.add_argument('--dispatch', help='Orca dispatch id (ctx_...) (without --task-id)')
    finish.add_argument('--report', help='Reviewed delegation-result report file')
    finish.add_argument('--orca', help='Absolute path of the Orca executable (default: ORCA_CLI_COMMAND)')
    finish.add_argument('--cleanup', choices=('auto', 'keep'), default='auto',
                        help='auto: after an accepted result release the worker and remove its clean new worktree')
    finish.set_defaults(run=run_delegate)
    clean = delegate_commands.add_parser('cleanup', help='Retry cleanup for a finished, accepted task')
    clean.add_argument('--task-id', required=True)
    clean.add_argument('--orca', help='Absolute path of the Orca executable (default: ORCA_CLI_COMMAND)')
    clean.set_defaults(run=run_delegate)
    show = delegate_commands.add_parser('status', help='List run records, what needs attention and the next command')
    show.add_argument('--task-id', help='Show one run record')
    show.add_argument('--offline', action='store_true', help='Do not query Orca; local run records only')
    show.add_argument('--orca', help='Absolute path of the Orca executable (default: ORCA_CLI_COMMAND)')
    show.set_defaults(run=run_delegate)
    def run_hook_install(args):
        from .codex_hook_install import run as run_install
        return run_install(args)
    hook_install = commands.add_parser('install-codex-hook', help='Install the user-level Codex route hook wrapper')
    hook_install.add_argument('--codex-home', help='Codex home directory (default: CODEX_HOME or ~/.codex)')
    hook_install.add_argument('--check', action='store_true', help='Report status without writing; exit 1 if not installed')
    hook_install.set_defaults(run=run_hook_install, host='codex')
    claude_install = commands.add_parser('install-claude-hook', help='Install the user-level Claude Code route hook wrapper')
    claude_install.add_argument('--claude-config-dir', help='Claude Code config directory (default: CLAUDE_CONFIG_DIR or ~/.claude)')
    claude_install.add_argument('--check', action='store_true', help='Report status without writing; exit 1 if not installed')
    claude_install.set_defaults(run=run_hook_install, host='claude')
    ingest = commands.add_parser('ingest-orca-result', help='Map a coordinator-supplied Orca receipt')
    ingest.add_argument('--request', required=True)
    ingest.add_argument('--worker-done', required=True)
    ingest.add_argument('--report')
    ingest.set_defaults(run=run)

    from .ops.cli import add_parser as add_ops_parser
    add_ops_parser(commands)

    validate = commands.add_parser("validate", help="공통 Agent Registry 검사")
    validate.add_argument("--registry", default=".agents/registry.json", help="검사할 JSON 레지스트리 경로")
    validate.set_defaults(run=_validate_registry)

    validate_personas = commands.add_parser(
        "validate-personas", help="전역 및 개인 페르소나 설정 검사"
    )
    validate_personas.add_argument(
        "--registry", default=".agents/registry.json", help="Agent Registry 경로"
    )
    validate_personas.add_argument(
        "--global-settings",
        default=".agents/persona-settings.json",
        help="공유 페르소나 설정 경로",
    )
    persona_scope = validate_personas.add_mutually_exclusive_group()
    persona_scope.add_argument(
        "--personal-settings",
        help="검사할 개인 설정 파일의 절대 경로 (생략하면 사용자 기본 경로)",
    )
    persona_scope.add_argument(
        "--global-only",
        action="store_true",
        help="개인 설정 파일을 읽지 않고 공유 설정만 검사",
    )
    validate_personas.set_defaults(run=_validate_personas)

    initialize_personas = commands.add_parser(
        "init-personal-personas", help="빈 개인 페르소나 설정 파일 생성"
    )
    initialize_personas.add_argument(
        "--personal-settings",
        help="생성할 개인 설정 파일의 절대 경로 (생략하면 사용자 기본 경로)",
    )
    initialize_personas.set_defaults(run=_initialize_personas)

    validate_overlay = commands.add_parser(
        "validate-project-overlay", help="개인 프로젝트 오버레이 검사 (개인 페르소나와 교차 검증)"
    )
    validate_overlay.add_argument(
        "--registry", default=".agents/registry.json", help="Agent Registry 경로"
    )
    validate_overlay.add_argument(
        "--global-settings",
        default=".agents/persona-settings.json",
        help="공유 페르소나 설정 경로",
    )
    validate_overlay.add_argument(
        "--personal-settings",
        help="교차 검증할 개인 페르소나 설정의 절대 경로 (생략하면 사용자 기본 경로)",
    )
    validate_overlay.add_argument(
        "--project-overlay",
        help="검사할 개인 프로젝트 오버레이의 절대 경로 (생략하면 사용자 기본 경로)",
    )
    validate_overlay.set_defaults(run=_validate_project_overlay)

    initialize_overlay = commands.add_parser(
        "init-project-overlay", help="빈 개인 프로젝트 오버레이 파일 생성"
    )
    initialize_overlay.add_argument(
        "--project-overlay",
        help="생성할 개인 프로젝트 오버레이의 절대 경로 (생략하면 사용자 기본 경로)",
    )
    initialize_overlay.set_defaults(run=_initialize_project_overlay)

    args = parser.parse_args(argv)
    try:
        return args.run(args)
    except (OSError, UnicodeError, json.JSONDecodeError, RegistryValidationError) as exc:
        print(f"검증 실패: {exc}", file=sys.stderr)
        return 1
    except PersonaSettingsError as exc:
        print(f"페르소나 설정 실패: {exc}", file=sys.stderr)
        return 1
    except ProjectOverlayError as exc:
        print(f"프로젝트 오버레이 실패: {exc}", file=sys.stderr)
        return 1
