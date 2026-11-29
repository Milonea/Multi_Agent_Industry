"""Opt-in Orca delegation commands (design: docs/design/orca-delegation-automation.md).

- `delegate start` (stage 2) plans a dispatch into a private run record directory and,
  only with --execute, starts the worker (`orchestration worker-start`). It never
  retries; a failed or unknown start is recorded and reported.
- `delegate finish` (stage 1) reads the settled Dispatch record from the local Orca
  (`orchestration worker-show`), builds the receipt from Orca's own facts instead of
  a hand-written one, checks that the agent Orca actually launched matches the
  request, and maps the result with the existing ingest logic.

Run records live outside every repository in `<private config>/runs/<task_id>/`
(0700 directory, 0600 files) and are never overwritten: plan files, then
`start.json`, then `finish.json`. They are kept until the user deletes them.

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

ALLOWED_SUBCOMMANDS = {("orchestration", "worker-show"), ("orchestration", "worker-start")}
ORCA_TIMEOUT_SECONDS = 30
# Orca waits up to 60 s for the worker's agent; never time out before Orca does.
WORKER_START_TIMEOUT_SECONDS = 150
RUN_RECORD_SCHEMA = "1.0"
MAX_ORCA_OUTPUT_BYTES = 5_000_000
_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,128}")
_TASK_ID_RE = re.compile(r"[0-9]{8}-[A-Za-z0-9_-]{1,100}")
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


def invoke_orca(orca: Path, subcommand: tuple[str, str], arguments: list[str], *,
                timeout: float = ORCA_TIMEOUT_SECONDS) -> tuple[int, dict]:
    """Run one allow-listed subcommand; return (exit code, parsed JSON object)."""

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
    if not isinstance(payload, dict):
        raise DelegateError("Orca returned an unexpected record")
    return completed.returncode, payload


def run_orca(orca: Path, subcommand: tuple[str, str], arguments: list[str], *,
             timeout: float = ORCA_TIMEOUT_SECONDS) -> dict:
    returncode, payload = invoke_orca(orca, subcommand, arguments, timeout=timeout)
    if returncode != 0 or payload.get("ok") is not True:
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


def runs_directory() -> Path:
    configured = os.environ.get("MULTI_AGENT_INDUSTRY_RUNS_DIR")
    if configured:
        path = Path(configured)
        if not path.is_absolute():
            raise DelegateError("MULTI_AGENT_INDUSTRY_RUNS_DIR must be an absolute path")
        return path
    from .private_files import user_config_directory
    return user_config_directory() / "runs"


def _task_directory(task_id: str) -> Path:
    if not isinstance(task_id, str) or _TASK_ID_RE.fullmatch(task_id) is None:
        raise DelegateError("task id must look like YYYYMMDD-name")
    return runs_directory() / task_id


def _write_record(path: Path, payload: dict) -> None:
    from .private_files import create_private_json
    from .delegation_contract import ROOT
    create_private_json(path, payload, repo_root=ROOT, label="run record", error=DelegateError)


def _read_record(path: Path, label: str):
    from .private_files import read_private_json
    from .delegation_contract import ROOT
    return read_private_json(path, repo_root=ROOT, label=label, error=DelegateError)


def _now() -> str:
    import datetime
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _identifier(value):
    return value if isinstance(value, str) and _ID_RE.fullmatch(value) else None


def start(args, *, timeout: float = WORKER_START_TIMEOUT_SECONDS) -> dict:
    from .orca_dispatch import plan

    directory = _task_directory(args.task_id)
    if not args.execute:
        # Dry run: plan in memory only; nothing is written and Orca is not run.
        args.output_dir = None
        output = plan(args)
        return {"executed": False, "task_id": args.task_id, "runtime_agent": output["request"]["runtime_agent"],
                "argv": output["argv"], "next": "Re-run with --execute to start the worker."}
    orca = resolve_orca(args.orca)
    if directory.exists() or directory.is_symlink():
        raise DelegateError("a run record for this task id already exists; use a new task id")
    # Check the command before writing anything; the plan is deterministic.
    args.output_dir = None
    preview = plan(args)["argv"]
    if preview[:5] != ["orca", "orchestration", "worker-start", "--environment", "local"]:
        raise DelegateError("dispatch plan has an unexpected command shape")
    if any("<" in item or ">" in item for item in preview):
        raise DelegateError("dispatch plan still has placeholders; pass --orca-repo-id or use a new-top-level workspace")
    parent = directory.parent
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "posix":
        os.chmod(parent, 0o700)
    args.output_dir = str(directory)
    output = plan(args)
    argv = output["argv"]
    base = {"schema_version": RUN_RECORD_SCHEMA, "task_id": args.task_id, "project": args.project,
            "role": args.role, "agent_id": output["request"]["agent_id"],
            "runtime_agent": output["request"]["runtime_agent"], "started_at": _now()}
    try:
        returncode, payload = invoke_orca(orca, ("orchestration", "worker-start"), argv[5:], timeout=timeout)
    except DelegateError as exc:
        # The worker may or may not exist (for example after a timeout). Never retry.
        _write_record(directory / "start.json", dict(base, state="start_unknown", error=str(exc)))
        raise DelegateError("worker start result is unknown; check `orca orchestration worker-list` "
                            "before doing anything else (no automatic retry)") from exc
    result = payload.get("result") if isinstance(payload.get("result"), dict) else {}
    dispatch_id, orca_task_id = _identifier(result.get("dispatchId")), _identifier(result.get("taskId"))
    if returncode != 0 or payload.get("ok") is not True or dispatch_id is None or orca_task_id is None:
        error = payload.get("error") if isinstance(payload.get("error"), dict) else {}
        failure = {key: error[key] for key in ("code", "failedStage", "requestId")
                   if isinstance(error.get(key), str) and _ID_RE.fullmatch(error[key])}
        _write_record(directory / "start.json", dict(base, state="start_failed", **failure))
        raise DelegateError("Orca did not start the worker" + (f" ({failure['code']})" if "code" in failure else "")
                            + "; see start.json in the run record (no automatic retry)")
    record = dict(base, state="started", dispatch_id=dispatch_id, orca_task_id=orca_task_id,
                  run_id=_identifier(result.get("runId")))
    _write_record(directory / "start.json", record)
    return {"executed": True, "task_id": args.task_id, "dispatch_id": dispatch_id, "orca_task_id": orca_task_id,
            "runtime_agent": record["runtime_agent"],
            "next": f"End your turn. When Orca reports worker_done, run: delegate finish --task-id {args.task_id} --report <report>"}


def finish(args, *, timeout: float = ORCA_TIMEOUT_SECONDS) -> dict:
    from adapters.orca.result import map_result, read_json
    from .orca_dispatch import load_registry

    directory = None
    if getattr(args, "task_id", None):
        if args.request or args.dispatch:
            raise DelegateError("use either --task-id or --request with --dispatch")
        directory = _task_directory(args.task_id)
        started = _read_record(directory / "start.json", "run record")
        if not isinstance(started, dict) or started.get("state") != "started":
            raise DelegateError("run record has no started worker for this task id")
        if (directory / "finish.json").exists():
            raise DelegateError("this task was already finished; see finish.json in the run record")
        args.dispatch = started.get("dispatch_id")
        request = _read_record(directory / "delegation-request.json", "run record")
        if not isinstance(request, dict) or request.get("task_id") != args.task_id:
            raise DelegateError("run record delegation request does not match the task id")
    else:
        if not args.request or not args.dispatch:
            raise DelegateError("pass --task-id, or both --request and --dispatch")
        request = read_json(args.request)
    if _ID_RE.fullmatch(args.dispatch or "") is None:
        raise DelegateError("invalid dispatch identifier")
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
    if directory is not None:
        _write_record(directory / "finish.json", {
            "schema_version": RUN_RECORD_SCHEMA, "task_id": args.task_id, "dispatch_id": args.dispatch,
            "finished_at": _now(), "accepted": output["accepted"], "status": output["result"]["status"],
            "handoff_status": output["handoff_status"], "valid_report": output["valid_report"],
            "orca_facts": output["orca_facts"]})
    return output


def run(args) -> int:
    try:
        output = start(args) if args.delegate_command == "start" else finish(args)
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
