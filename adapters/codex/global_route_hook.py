#!/usr/bin/env python3
"""User-level UserPromptSubmit wrapper for the Multi Agent Industry route hook.

`python -m agent_runtime install-codex-hook` and `install-claude-hook` copy this file
into the private user configuration directory (outside every repository) and register
it in the user's Codex hooks.json or Claude Code settings.json, so MAI routing and the
persona/response-language context also apply outside the MAI checkout. Codex and
Claude Code use the same UserPromptSubmit input and output fields.

Rules:
- Codex (default): inside the MAI checkout the project-level hook already runs, so
  this wrapper emits nothing (no duplicate context).
- Claude Code (`--host claude`): MAI ships no project-level Claude hook, so the
  wrapper always delegates, including inside the MAI checkout.
- If the MAI checkout or its route hook is missing, emit nothing (fail open), so a
  moved or deleted checkout never blocks every Codex prompt on the machine.
- Otherwise delegate to adapters/codex/route_agent.py unchanged, keeping its
  fail-closed semantics; a crash or timeout of the delegate is reported as a block.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

# The installer replaces this line with the absolute checkout path. Uninstalled
# copies (for example this file inside the checkout) fall back to their own location.
INSTALLED_ROOT = None
MAX_INPUT_BYTES = 1_000_000
TIMEOUT_SECONDS = 9


def mai_root() -> Path:
    configured = os.environ.get("MULTI_AGENT_INDUSTRY_ROOT")
    if configured:
        return Path(configured)
    if INSTALLED_ROOT:
        return Path(INSTALLED_ROOT)
    return Path(__file__).resolve().parents[2]


def _inside(path: Path, root: Path) -> bool:
    try:
        candidate = path.resolve()
        base = root.resolve()
    except OSError:
        return False
    for ancestor in (candidate, *candidate.parents):
        try:
            if ancestor == base or (ancestor.exists() and os.path.samefile(ancestor, base)):
                return True
        except OSError:
            continue
    return False


def _block(reason: str) -> None:
    sys.stdout.write(json.dumps({"decision": "block", "reason": reason}) + "\n")


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if arguments not in ([], ["--host", "claude"]):
        # Never fall back to the Codex skip rule on an unexpected command line.
        sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
        _block("Multi Agent Industry route hook was called with unsupported arguments")
        return 0
    claude_host = arguments == ["--host", "claude"]
    root = mai_root()
    route_hook = root / "adapters" / "codex" / "route_agent.py"
    raw = sys.stdin.buffer.read(MAX_INPUT_BYTES + 1)
    if not route_hook.is_file():
        return 0
    try:
        event = json.loads(raw.decode("utf-8")) if len(raw) <= MAX_INPUT_BYTES else {}
    except (UnicodeError, json.JSONDecodeError):
        event = {}
    cwd = event.get("cwd") if isinstance(event, dict) else None
    if not claude_host and isinstance(cwd, str) and cwd and _inside(Path(cwd), root):
        return 0
    try:
        result = subprocess.run(
            [sys.executable, str(route_hook)],
            input=raw,
            capture_output=True,
            timeout=TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        _block("Multi Agent Industry route hook did not complete")
        return 0
    if result.returncode != 0 or not result.stdout.strip():
        _block("Multi Agent Industry route hook failed closed")
        return 0
    sys.stdout.buffer.write(result.stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
