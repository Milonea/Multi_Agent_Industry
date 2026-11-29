"""Opt-in Orca delegation commands (design: docs/design/orca-delegation-automation.md).

Stage 1 implements `delegate finish`: it reads the settled Dispatch record from the
local Orca (`orchestration worker-show`), builds the receipt from Orca's own facts
instead of a hand-written one, checks that the agent Orca actually launched matches
the request, and maps the result with the existing ingest logic.

Execution boundary:
- Orca is run only from an absolute executable path (--orca or ORCA_CLI_COMMAND),
  never looked up on PATH and never through a shell.
- Only allow-listed subcommands are run, always with `--environment local --json`.
- Calls are time-limited, output is size-limited and parsed as strict JSON, and error
  messages contain no paths, prompts or report bodies.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
import sys

ALLOWED_SUBCOMMANDS = {("orchestration", "worker-show")}
ORCA_TIMEOUT_SECONDS = 30
MAX_ORCA_OUTPUT_BYTES = 5_000_000
_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")
_KNOWN_OUTCOMES = {"succeeded", "failed"}
_SETTLED_DISPATCH_STATUSES = {"completed", "failed"}


class DelegateError(ValueError):
    """Refusal whose message contains no private paths or report content."""


def resolve_orca(explicit: str | None) -> Path:
    value = explicit or os.environ.get("ORCA_CLI_COMMAND")
    if not value:
        raise DelegateError("Orca executable not configured; pass --orca or set ORCA_CLI_COMMAND")
    path = Path(value)
    if not path.is_absolute():
        raise DelegateError("Orca executable must be an absolute path")
    if not path.is_file():
        raise DelegateError("Orca executable not found")
    return path


def run_orca(orca: Path, subcommand: tuple[str, str], arguments: list[str], *,
             timeout: float = ORCA_TIMEOUT_SECONDS) -> dict:
    if subcommand not in ALLOWED_SUBCOMMANDS:
        raise DelegateError("Orca subcommand is not allowed")
    argv = [str(orca), *subcommand, "--environment", "local", *arguments, "--json"]
    try:
        completed = subprocess.run(argv, capture_output=True, timeout=timeout, check=False, shell=False)
    except subprocess.TimeoutExpired as exc:
        raise DelegateError("Orca did not answer in time") from exc
    except OSError as exc:
        raise DelegateError("Orca could not be started") from exc
    if len(completed.stdout) > MAX_ORCA_OUTPUT_BYTES:
        raise DelegateError("Orca output exceeds size limit")
    try:
        payload = json.loads(completed.stdout.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise DelegateError("Orca returned invalid JSON") from exc
    if completed.returncode != 0 or not isinstance(payload, dict) or payload.get("ok") is not True:
        raise DelegateError("Orca refused the request")
    result = payload.get("result")
    if not isinstance(result, dict):
        raise DelegateError("Orca returned an unexpected record")
    return result


def _get(record, *keys):
    for key in keys:
        if not isinstance(record, dict):
            return None
        record = record.get(key)
    return record


def dispatch_facts(record: dict, dispatch_id: str) -> dict:
    """Reduce a `worker-show --full` record to the facts ingest needs. No paths."""

    if _get(record, "dispatch", "id") != dispatch_id:
        raise DelegateError("Orca record does not match the requested dispatch")
    task_id = _get(record, "dispatch", "taskId")
    if not isinstance(task_id, str) or _ID_RE.fullmatch(task_id) is None:
        raise DelegateError("Orca record has no valid task identity")
    status = _get(record, "dispatch", "status")
    settled = status in _SETTLED_DISPATCH_STATUSES or _get(record, "projection", "stage", "detail") == "settled"
    effects = _get(record, "worker", "effects")
    effects = effects if isinstance(effects, list) else []
    terminal_created = any(isinstance(e, dict) and e.get("kind") == "terminal" and e.get("role") == "agent"
                           and e.get("action") == "created" for e in effects)
    input_accepted = any(isinstance(e, dict) and e.get("kind") == "dispatch_input" and e.get("state") == "accepted"
                         for e in effects)
    outcome = _get(record, "projection", "outcome")
    agent = _get(record, "worker", "startOptions", "launch", "effective", "agent")
    return {
        "task_id": task_id,
        "dispatch_id": dispatch_id,
        "settled": bool(settled),
        "outcome": outcome if outcome in _KNOWN_OUTCOMES else None,
        "liveness": _get(record, "projection", "liveness", "verdict") if isinstance(
            _get(record, "projection", "liveness", "verdict"), str) else None,
        "runtime_agent": agent if isinstance(agent, str) and re.fullmatch(r"[a-z0-9_]{1,64}", agent) else None,
        "runtime_executed": terminal_created and input_accepted,
    }


def receipt_from_facts(facts: dict) -> dict:
    receipt = {"taskId": facts["task_id"], "dispatchId": facts["dispatch_id"], "filesModified": [],
               "runtime_executed": facts["runtime_executed"]}
    if facts["outcome"] is not None:
        receipt["outcome"] = facts["outcome"]
    else:
        # Settled without a recognised outcome: never promote it to completion.
        receipt["stopReason"] = "unverifiable"
    return receipt


def finish(args, *, timeout: float = ORCA_TIMEOUT_SECONDS) -> dict:
    from adapters.orca.result import map_result, read_json
    from .orca_dispatch import load_registry

    if _ID_RE.fullmatch(args.dispatch or "") is None:
        raise DelegateError("invalid dispatch identifier")
    request = read_json(args.request)
    orca = resolve_orca(args.orca)
    record = run_orca(orca, ("orchestration", "worker-show"), ["--dispatch", args.dispatch, "--full"], timeout=timeout)
    facts = dispatch_facts(record, args.dispatch)
    if not facts["settled"]:
        raise DelegateError("worker has not settled; run this after Orca reports worker_done")
    report = None
    if args.report:
        try:
            report = read_json(args.report)
        except ValueError:
            report = None
    refusal = None
    if not isinstance(request, dict) or facts["runtime_agent"] != request.get("runtime_agent"):
        # The agent Orca launched is authoritative; a mismatched report is not trusted.
        refusal = "runtime agent launched by Orca does not match the request"
        report = None
    output = map_result(request, receipt_from_facts(facts), load_registry(), report)
    if refusal is not None:
        output["accepted"] = False
        output["reason"] = refusal
    output["orca_facts"] = {key: facts[key] for key in ("outcome", "liveness", "runtime_agent", "runtime_executed", "settled")}
    return output


def run(args) -> int:
    try:
        output = finish(args)
    except DelegateError as exc:
        print("Command refused: " + str(exc), file=sys.stderr)
        return 1
    except (UnicodeError, json.JSONDecodeError):
        print("Command refused: invalid text or JSON input.", file=sys.stderr)
        return 1
    except ValueError as exc:
        print("Command refused: " + str(exc), file=sys.stderr)
        return 1
    except (OSError, RecursionError, TypeError):
        print("Command refused: invalid or unreadable input.", file=sys.stderr)
        return 1
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return 0
