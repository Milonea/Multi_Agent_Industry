"""Install the user-level Codex route hook wrapper without touching existing hooks.

The installer:
- copies adapters/codex/global_route_hook.py into the private user configuration
  directory with this checkout's path embedded (0700 directory, 0600 file);
- appends one UserPromptSubmit group to the user's Codex hooks.json if no group
  already runs the wrapper. Existing groups keep their order and position, so
  Codex trust records for them stay valid; a backup is written before any change.

Codex still asks the user to review and trust the new hook in an interactive
session. The installer never edits Codex trust state.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shlex
import tempfile
import time

from .private_files import user_config_directory

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "adapters" / "codex" / "global_route_hook.py"
WRAPPER_NAME = "global_route_hook.py"
ROOT_MARKER = "INSTALLED_ROOT = None\n"
STATUS_MESSAGE = "MAI 라우팅 확인 중"
HOOK_TIMEOUT = 10
# Claude Code: the wrapper's own child timeout is 9 s, so leave a clear margin, and make
# a hook that cannot start, times out or prints invalid output block the prompt
# (`onFailure`, Claude Code 2.1.295+), matching the wrapper's fail-closed delegation.
CLAUDE_HOOK_TIMEOUT = 20
CLAUDE_ON_FAILURE = "block"
MAX_HOOKS_BYTES = 2_000_000
_UNSAFE_COMMAND_CHARS = re.compile(r'["$`\\\n\r]')


class HookInstallError(ValueError):
    """Refusal with a message that contains no private paths."""


@dataclass(frozen=True)
class InstallPlan:
    wrapper_path: Path
    wrapper_text: str
    hooks_path: Path
    hooks: dict
    command: str
    wrapper_current: bool
    hook_registered: bool
    host: str = "codex"

    @property
    def up_to_date(self) -> bool:
        return self.wrapper_current and self.hook_registered


def default_codex_home() -> Path:
    configured = os.environ.get("CODEX_HOME")
    return Path(configured).expanduser() if configured else Path.home() / ".codex"


def default_claude_config_dir() -> Path:
    configured = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(configured).expanduser() if configured else Path.home() / ".claude"


HOSTS = {
    # host: (settings file name, label, extra wrapper arguments)
    "codex": ("hooks.json", "Codex hooks.json", ""),
    "claude": ("settings.json", "Claude Code settings.json", " --host claude"),
}


def wrapper_text(mai_root: Path) -> str:
    template = TEMPLATE.read_text(encoding="utf-8")
    if template.count(ROOT_MARKER) != 1:
        raise HookInstallError("wrapper template is missing its root marker")
    return template.replace(ROOT_MARKER, f"INSTALLED_ROOT = {json.dumps(str(mai_root))}\n")


def hook_command(wrapper_path: Path, host: str = "codex") -> str:
    text = str(wrapper_path)
    if _UNSAFE_COMMAND_CHARS.search(text):
        raise HookInstallError("wrapper path contains characters that cannot be quoted safely")
    return f'python3 "{text}"' + HOSTS[host][2]


def _load_hooks(path: Path, label: str = "Codex hooks.json") -> dict:
    if not path.exists():
        return {"hooks": {}}
    if not path.is_file():
        raise HookInstallError(f"{label} is not a regular file")
    raw = path.read_bytes()
    if len(raw) > MAX_HOOKS_BYTES:
        raise HookInstallError(f"{label} exceeds size limit")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise HookInstallError(f"{label} is not valid JSON") from exc
    if not isinstance(data, dict):
        raise HookInstallError(f"{label} must be a JSON object")
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise HookInstallError(f"{label} 'hooks' must be an object")
    groups = hooks.get("UserPromptSubmit", [])
    if not isinstance(groups, list) or not all(isinstance(group, dict) for group in groups):
        raise HookInstallError(f"{label} UserPromptSubmit must be a list of objects")
    for group in groups:
        if not isinstance(group.get("hooks", []), list):
            raise HookInstallError(f"{label} UserPromptSubmit group hooks must be a list")
    return data


def _expected_argv(wrapper_path: Path, host: str) -> list[str]:
    return ["python3", str(wrapper_path), *HOSTS[host][2].split()]


def _required_fields(host: str) -> dict:
    """Fields a registered entry must carry to count as current (Claude: fail closed)."""

    if host == "claude":
        return {"type": "command", "timeout": CLAUDE_HOOK_TIMEOUT, "onFailure": CLAUDE_ON_FAILURE}
    return {}


def _matching_hooks(hooks: dict, wrapper_path: Path, host: str) -> list[dict]:
    """Hook entries that run exactly this wrapper with exactly this host's arguments."""

    expected = _expected_argv(wrapper_path, host)
    found = []
    for group in hooks["hooks"].get("UserPromptSubmit", []):
        for hook in group.get("hooks", []):
            command = hook.get("command") if isinstance(hook, dict) else None
            if not isinstance(command, str):
                continue
            try:
                argv = shlex.split(command)
            except ValueError:
                continue
            if argv == expected:
                found.append(hook)
    return found


def _registered(hooks: dict, wrapper_path: Path, host: str = "codex") -> bool:
    """True only for an exact command that also carries the host's required fields."""

    required = _required_fields(host)
    return any(all(hook.get(key) == value for key, value in required.items())
               for hook in _matching_hooks(hooks, wrapper_path, host))


def plan_install(*, codex_home: Path | None = None, config_dir: Path | None = None,
                 mai_root: Path = ROOT, host: str = "codex", claude_config_dir: Path | None = None) -> InstallPlan:
    if host not in HOSTS:
        raise HookInstallError("unsupported hook host")
    if os.name == "nt":
        raise HookInstallError(f"install-{host}-hook supports macOS and Linux only")
    file_name, label, _ = HOSTS[host]
    wrapper_path = (config_dir or user_config_directory()) / "tools" / WRAPPER_NAME
    settings_home = (claude_config_dir or default_claude_config_dir()) if host == "claude" else (codex_home or default_codex_home())
    # Follow a symlinked settings file to its target so the link (for example a
    # dotfiles checkout) is kept and the hook lands in the file the host reads.
    hooks_path = (settings_home / file_name).resolve()
    if wrapper_path.parent.resolve().is_relative_to(mai_root.resolve()):
        raise HookInstallError("private configuration directory must be outside the checkout")
    text = wrapper_text(mai_root.resolve())
    command = hook_command(wrapper_path, host)
    hooks = _load_hooks(hooks_path, label)
    current = wrapper_path.is_file() and wrapper_path.read_text(encoding="utf-8") == text
    return InstallPlan(wrapper_path, text, hooks_path, hooks, command, current,
                       _registered(hooks, wrapper_path, host), host)


def _atomic_write(path: Path, text: str, mode: int) -> None:
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix="." + path.name + ".")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
        os.chmod(temp, mode)
        os.replace(temp, path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


def _exclusive_write(path: Path, data: bytes) -> None:
    """Create a new 0600 file; never overwrite an existing backup."""

    candidate, counter = path, 1
    while True:
        try:
            descriptor = os.open(candidate, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            break
        except FileExistsError:
            counter += 1
            candidate = path.with_name(f"{path.name}-{counter}")
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(data)


def apply_install(plan: InstallPlan) -> dict:
    changes = []
    if not plan.wrapper_current:
        plan.wrapper_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(plan.wrapper_path.parent, 0o700)
        _atomic_write(plan.wrapper_path, plan.wrapper_text, 0o600)
        changes.append("wrapper")
    # Always decide from the latest file, whatever the plan saw: another tool may have
    # changed it since planning, including removing a previously registered hook.
    plan.hooks_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    label = HOSTS[plan.host][1]
    before = plan.hooks_path.read_bytes() if plan.hooks_path.exists() else None
    latest = _load_hooks(plan.hooks_path, label)
    if not _registered(latest, plan.wrapper_path, plan.host):
        mode = 0o600
        if before is not None:
            mode = plan.hooks_path.stat().st_mode & 0o777
            backup = plan.hooks_path.with_name(f"{plan.hooks_path.name}.mai-backup-{time.strftime('%Y%m%d%H%M%S')}")
            _exclusive_write(backup, before)
            changes.append("backup")
        outdated = _matching_hooks(latest, plan.wrapper_path, plan.host) if plan.host == "claude" else []
        if outdated:
            # Claude Code keeps no per-index trust, so an older entry is upgraded in place
            # instead of adding a second, possibly fail-open copy.
            for hook in outdated:
                hook.update(_required_fields(plan.host))
            changes.append("upgraded")
        else:
            # Append only: existing groups keep their index, so Codex trust stays valid.
            if plan.host == "claude":
                entry = {"type": "command", "command": plan.command, "timeout": CLAUDE_HOOK_TIMEOUT,
                         "onFailure": CLAUDE_ON_FAILURE}
            else:
                entry = {"type": "command", "command": plan.command, "timeout": HOOK_TIMEOUT,
                         "statusMessage": STATUS_MESSAGE}
            latest["hooks"].setdefault("UserPromptSubmit", []).append({"hooks": [entry]})
        text = json.dumps(latest, ensure_ascii=False, indent=2) + "\n"
        # Plain files offer no cross-tool lock: keep the unchecked window to the
        # compare-and-replace below, and verify the result afterwards.
        current = plan.hooks_path.read_bytes() if plan.hooks_path.exists() else None
        if current != before:
            raise HookInstallError(f"{label} changed during install; nothing was written, run the command again")
        _atomic_write(plan.hooks_path, text, mode)
        if plan.hooks_path.read_bytes() != text.encode("utf-8"):
            raise HookInstallError(f"{label} was changed by another program right after the install; "
                                   "check it and run the command again")
        changes.append(plan.hooks_path.name)
    registered = plan.hooks_path.name in changes
    return {"changed": changes, "trust_review_required": registered and plan.host == "codex",
            "restart_required": registered and plan.host == "claude"}


def run(args) -> int:
    import sys
    host = getattr(args, "host", "codex")
    try:
        if host == "claude":
            directory = getattr(args, "claude_config_dir", None)
            plan = plan_install(host="claude", claude_config_dir=Path(directory).expanduser() if directory else None)
        else:
            plan = plan_install(codex_home=Path(args.codex_home).expanduser() if args.codex_home else None)
        status = {"wrapper_current": plan.wrapper_current, "hook_registered": plan.hook_registered}
        if args.check:
            print(json.dumps(status, indent=2))
            return 0 if plan.up_to_date else 1
        result = apply_install(plan)
    except HookInstallError as exc:
        print("Command refused: " + str(exc), file=sys.stderr)
        return 1
    except OSError:
        print("Command refused: could not read or write the hook files.", file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    if result["trust_review_required"]:
        print("Open Codex interactively once and trust the new UserPromptSubmit hook when prompted.", file=sys.stderr)
    if result["restart_required"]:
        print("Claude Code usually picks up settings changes in running sessions; start a new session if the hook "
              "does not run.", file=sys.stderr)
    return 0
