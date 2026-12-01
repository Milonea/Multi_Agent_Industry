"""Opt-in Orca delegation commands (design: docs/design/orca-delegation-automation.md).

- `delegate start` (stage 2) plans a dispatch into a private run record directory and,
  only with --execute, starts the worker (`orchestration worker-start`). It never
  retries; a failed or unknown start is recorded and reported.
- `delegate finish` (stage 1) reads the settled Dispatch record from the local Orca
  (`orchestration worker-show`), builds the receipt from Orca's own facts instead of
  a hand-written one, checks that the agent Orca actually launched matches the
  request, and maps the result with the existing ingest logic.
- Cleanup (stage 3, `--cleanup auto` by default): after an accepted result only,
  release the worker (`orchestration worker-release`), then remove the worker's
  worktree (`worktree rm --delete-branch`) only when Orca created it as a new
  top-level worktree for this worker, it is a git worktree root outside the MAI
  checkout and the caller's directory, it has no uncommitted or untracked changes,
  and its HEAD has no commits missing from every remote. The checks use read-only
  git commands. After the worktree is gone, also remove the branch recorded when
  the worker started only when it is no longer checked out and its tip is on a
  remote. Anything uncertain keeps the worktree or branch and reports why.
  `delegate cleanup --task-id` retries cleanup for a finished task.
- `delegate status` (stage 4) lists run records with their local state, whether a
  person must look at them, and the next command. It only reads run records and,
  for started tasks that are not finished, queries Orca read-only (`worker-show`).

Run records live outside every repository in `<private config>/runs/<task_id>/`
(0700 directory, 0600 files) and are never overwritten: plan files, then
`start.json`, then `finish.json` and up to `finish-5.json`. They are kept until the user deletes them.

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

ALLOWED_SUBCOMMANDS = {
    ("orchestration", "worker-show"), ("orchestration", "worker-start"),
    ("orchestration", "worker-release"), ("worktree", "rm"),
}
GIT_TIMEOUT_SECONDS = 30
_RELEASE_DONE = {"released", "already_released", "retained"}
_FINAL_WORKTREE_STATES = {"removed", "already_removed", "none"}
_FINAL_INITIAL_BRANCH_STATES = {"deleted", "absent", "not_recorded"}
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

    def __init__(self, message: str = "", *, code: str | None = None):
        super().__init__(message)
        self.code = code  # Orca error code (identifier only), when Orca returned one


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


def created_worktree_path(record: dict) -> Path | None:
    """Path of the top-level worktree Orca created for this worker, if any. Private."""

    effects = _get(record, "worker", "effects")
    for effect in effects if isinstance(effects, list) else []:
        if (isinstance(effect, dict) and effect.get("kind") == "worktree"
                and effect.get("action") == "created_top_level" and isinstance(effect.get("id"), str)):
            _, separator, location = effect["id"].partition("::")
            if separator and location and Path(location).is_absolute():
                return Path(location)
    return None


def _run_git(prefix: list[str], arguments: list[str]) -> str:
    import shutil
    git = shutil.which("git")
    if git is None:
        raise DelegateError("git is not available for the cleanup checks")
    environment = dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0")
    try:
        completed = subprocess.run([git, *prefix, *arguments], capture_output=True, check=False,
                                   timeout=GIT_TIMEOUT_SECONDS, env=environment, shell=False,
                                   text=True, encoding="utf-8", errors="replace")
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DelegateError("git cleanup check could not run") from exc
    if completed.returncode != 0:
        raise DelegateError("git cleanup check failed")
    return completed.stdout


def _git(path: Path, arguments: list[str]) -> str:
    return _run_git(["-C", str(path)], arguments)


def _git_dir(path: Path, arguments: list[str]) -> str:
    return _run_git(["--git-dir=" + str(path)], arguments)


def _workspace_path(value) -> Path | None:
    if not isinstance(value, str):
        return None
    repository, separator, location = value.partition("::")
    path = Path(location)
    if not repository or not separator or not location or not path.is_absolute():
        return None
    return path


def _initial_branch_metadata(start_result: dict) -> dict:
    """Read private cleanup metadata from a successful worker-start receipt."""

    path = _workspace_path(start_result.get("workspace"))
    if path is None:
        return {}
    try:
        branch_lines = _git(path, ["rev-parse", "--abbrev-ref", "HEAD"]).strip().splitlines()
        common_lines = _git(path, ["rev-parse", "--path-format=absolute", "--git-common-dir"]).strip().splitlines()
    except (DelegateError, OSError, ValueError):
        return {}
    if len(branch_lines) != 1 or not branch_lines[0] or branch_lines[0] == "HEAD" or len(common_lines) != 1:
        return {}
    common = Path(common_lines[0])
    if not common.is_absolute():
        return {}
    return {"initial_branch": branch_lines[0], "git_common_dir": str(common)}


def _initial_branch_default(start_record: dict | None) -> dict:
    recorded = (isinstance(start_record, dict) and isinstance(start_record.get("initial_branch"), str)
                and bool(start_record["initial_branch"]) and isinstance(start_record.get("git_common_dir"), str)
                and bool(start_record["git_common_dir"]))
    if not recorded:
        return {"initial_branch": "not_recorded",
                "initial_branch_reason": "initial branch metadata was not recorded"}
    return {"initial_branch": "kept", "initial_branch_reason": "the worktree was not removed"}


def _is_remote_default_branch(common: Path, branch: str) -> bool:
    prefix = "refs/remotes/"
    output = _git_dir(common, ["for-each-ref", "--format=%(refname)%09%(symref)", prefix])
    for line in output.splitlines():
        ref, separator, target = line.partition("\t")
        if not separator or not ref.startswith(prefix) or not ref.endswith("/HEAD"):
            continue
        remote = ref[len(prefix):-len("/HEAD")]
        target_prefix = prefix + remote + "/"
        if remote and target.startswith(target_prefix) and target[len(target_prefix):] == branch:
            return True
    return False


def _cleanup_initial_branch(start_record: dict | None) -> dict:
    """Delete the recorded original branch only after proving every safety condition."""

    default = _initial_branch_default(start_record)
    if default["initial_branch"] == "not_recorded":
        return default
    branch = start_record["initial_branch"]
    if branch in {"main", "master"}:
        return {"initial_branch": "kept",
                "initial_branch_reason": "initial branch is the repository default branch"}
    common = Path(start_record["git_common_dir"])
    if not common.is_absolute():
        return {"initial_branch": "kept", "initial_branch_reason": "recorded git metadata is invalid"}
    ref = "refs/heads/" + branch
    try:
        if _git_dir(common, ["check-ref-format", "--branch", branch]).strip() != branch:
            return {"initial_branch": "kept", "initial_branch_reason": "recorded initial branch is invalid"}
        if _is_remote_default_branch(common, branch):
            return {"initial_branch": "kept",
                    "initial_branch_reason": "initial branch is the repository default branch"}
        refs = _git_dir(common, ["for-each-ref", "--format=%(refname)", ref]).splitlines()
        if ref not in refs:
            return {"initial_branch": "absent", "initial_branch_reason": "initial branch no longer exists"}
        worktrees = _git_dir(common, ["worktree", "list", "--porcelain"]).splitlines()
        if "branch " + ref in worktrees:
            return {"initial_branch": "kept",
                    "initial_branch_reason": "initial branch is checked out in a worktree"}
        if _git_dir(common, ["rev-list", "--count", ref, "--not", "--remotes"]).strip() != "0":
            return {"initial_branch": "kept",
                    "initial_branch_reason": "initial branch has commits that are on no remote"}
    except (DelegateError, OSError, ValueError):
        return {"initial_branch": "kept",
                "initial_branch_reason": "initial branch safety checks could not be completed"}
    try:
        _git_dir(common, ["branch", "-d", "--", branch])
    except (DelegateError, OSError, ValueError):
        return {"initial_branch": "kept",
                "initial_branch_reason": "git refused to safely delete the initial branch"}
    return {"initial_branch": "deleted", "initial_branch_reason": "initial branch was safely deleted"}


def worktree_removal_blocker(path: Path) -> str | None:
    """Return why the worktree must be kept, or None when removal is safe."""

    from .delegation_contract import ROOT
    from .path_identity import is_within

    if path.is_symlink() or not path.is_dir():
        return "worktree is not a plain directory"
    resolved = path.resolve()
    if is_within(resolved, ROOT) or is_within(ROOT, resolved):
        return "worktree overlaps the Multi Agent Industry checkout"
    if is_within(Path.cwd(), resolved):
        return "the current directory is inside the worktree"
    top = Path(_git(path, ["rev-parse", "--show-toplevel"]).strip())
    try:
        same_root = os.path.samefile(top, resolved)
    except OSError:
        same_root = False
    if not same_root:
        return "path is not a git worktree root"
    if _git(path, ["status", "--porcelain=v1", "--untracked-files=all"]).strip():
        return "worktree has uncommitted or untracked changes"
    if _git(path, ["rev-list", "--count", "HEAD", "--not", "--remotes"]).strip() != "0":
        return "worktree branch has commits that are on no remote"
    return None


def cleanup(orca: Path, dispatch_id: str, record: dict, *, accepted: bool, mode: str = "auto",
            start_record: dict | None = None, timeout: float = ORCA_TIMEOUT_SECONDS) -> dict:
    """Release and remove only what is provably safe. Never raises; reports instead."""

    summary = {"mode": mode, "released": False, "release_state": None, "worktree": "kept", "reason": None,
               **_initial_branch_default(start_record)}
    if mode == "keep":
        summary["reason"] = "cleanup disabled (--cleanup keep)"
        return summary
    if not accepted:
        summary["reason"] = "result was not accepted; nothing was cleaned up"
        return summary
    try:
        returncode, payload = invoke_orca(orca, ("orchestration", "worker-release"), ["--dispatch", dispatch_id],
                                          timeout=timeout)
        state = _get(payload, "result", "state")
        summary["release_state"] = _identifier(state)
        if returncode != 0 or payload.get("ok") is not True or state not in _RELEASE_DONE:
            summary["reason"] = "worker release did not complete; the worktree was kept"
            return summary
        summary["released"] = state in {"released", "already_released"}
        path = created_worktree_path(record)
        if path is None:
            summary["worktree"] = "none"
            return summary
        if not path.exists() and not path.is_symlink():
            summary["worktree"] = "already_removed"
            summary.update(_cleanup_initial_branch(start_record))
            return summary
        blocker = worktree_removal_blocker(path)
        if blocker is not None:
            summary["reason"] = blocker
            return summary
        returncode, payload = invoke_orca(orca, ("worktree", "rm"), ["--worktree", "path:" + str(path), "--delete-branch"],
                                          timeout=timeout)
        if returncode == 0 and payload.get("ok") is True:
            summary["worktree"] = "removed"
            summary.update(_cleanup_initial_branch(start_record))
        else:
            summary["reason"] = "Orca did not remove the worktree"
    except DelegateError as exc:
        summary["reason"] = str(exc)
    except (OSError, ValueError):
        summary["reason"] = "cleanup could not complete; the worktree was kept"
    return summary


def _cleanup_is_final(summary: dict) -> bool:
    initial_branch = summary.get("initial_branch")
    return (summary.get("worktree") in _FINAL_WORKTREE_STATES
            and summary.get("release_state") in _RELEASE_DONE
            and (initial_branch is None or initial_branch in _FINAL_INITIAL_BRANCH_STATES))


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
                            + "; see start.json in the run record (no automatic retry)", code=failure.get("code"))
    record = dict(base, state="started", dispatch_id=dispatch_id, orca_task_id=orca_task_id,
                  run_id=_identifier(result.get("runId")), **_initial_branch_metadata(result))
    _write_record(directory / "start.json", record)
    return {"executed": True, "task_id": args.task_id, "dispatch_id": dispatch_id, "orca_task_id": orca_task_id,
            "runtime_agent": record["runtime_agent"],
            "next": f"End your turn. When Orca reports worker_done, run: delegate finish --task-id {args.task_id} --report <report>"}


def _latest_finish(directory: Path) -> tuple[int, Path]:
    records = [(1, directory / "finish.json")]
    for path in directory.glob("finish-*.json"):
        match = re.fullmatch(r"finish-([2-9][0-9]*|1[0-9]+)\.json", path.name)
        if match:
            records.append((int(match[1]), path))
    return max(records, key=lambda item: item[0])


def finish(args, *, timeout: float = ORCA_TIMEOUT_SECONDS) -> dict:
    from adapters.orca.result import map_result, read_json
    from .orca_dispatch import load_registry

    directory = None
    started = None
    finish_number = 1
    if getattr(args, "task_id", None):
        if args.request or args.dispatch:
            raise DelegateError("use either --task-id or --request with --dispatch")
        directory = _task_directory(args.task_id)
        started = _read_record(directory / "start.json", "run record")
        if not isinstance(started, dict) or started.get("state") != "started":
            raise DelegateError("run record has no started worker for this task id")
        latest_number, latest_path = _latest_finish(directory)
        if latest_path.exists():
            latest = _read_record(latest_path, "run record")
            if not isinstance(latest, dict) or latest.get("accepted") is not False:
                raise DelegateError("this task was already finished; latest result is not rejected")
            if latest_number >= 5:
                raise DelegateError("maximum finish attempts (5) reached")
            if not args.report:
                raise DelegateError("--report is required to finish a rejected task again")
            finish_number = latest_number + 1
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
    output["cleanup"] = cleanup(orca, args.dispatch, record, accepted=bool(output["accepted"]),
                                mode=getattr(args, "cleanup", None) or "auto", start_record=started, timeout=timeout)
    if directory is not None:
        _write_record(directory / ("finish.json" if finish_number == 1 else f"finish-{finish_number}.json"), {
            "schema_version": RUN_RECORD_SCHEMA, "task_id": args.task_id, "dispatch_id": args.dispatch,
            "finished_at": _now(), "accepted": output["accepted"], "status": output["result"]["status"],
            "handoff_status": output["handoff_status"], "valid_report": output["valid_report"],
            "orca_facts": output["orca_facts"], "cleanup": output["cleanup"]})
    return output


def cleanup_task(args, *, timeout: float = ORCA_TIMEOUT_SECONDS) -> dict:
    """Retry cleanup for a finished, accepted task (for example after release_pending)."""

    directory = _task_directory(args.task_id)
    finished = _read_record(_latest_finish(directory)[1], "run record")
    if not isinstance(finished, dict):
        raise DelegateError("this task has not been finished; run delegate finish first")
    if finished.get("accepted") is not True:
        raise DelegateError("this task's result was not accepted; clean it up manually after review")
    if (directory / "cleanup.json").exists() or _cleanup_is_final(finished.get("cleanup") or {}):
        raise DelegateError("this task was already cleaned up")
    dispatch_id = finished.get("dispatch_id")
    if _ID_RE.fullmatch(dispatch_id or "") is None:
        raise DelegateError("run record has an invalid dispatch identifier")
    started = _read_record(directory / "start.json", "run record")
    orca = resolve_orca(args.orca)
    record = run_orca(orca, ("orchestration", "worker-show"), ["--dispatch", dispatch_id, "--full"], timeout=timeout)
    if not dispatch_facts(record, dispatch_id)["settled"]:
        raise DelegateError("worker has not settled")
    summary = cleanup(orca, dispatch_id, record, accepted=True, start_record=started, timeout=timeout)
    if _cleanup_is_final(summary):
        _write_record(directory / "cleanup.json", {"schema_version": RUN_RECORD_SCHEMA, "task_id": args.task_id,
                                                   "dispatch_id": dispatch_id, "cleaned_at": _now(), "cleanup": summary})
    return {"task_id": args.task_id, "cleanup": summary}


def _run_state(directory: Path) -> dict:
    """Local state of one run record, without Orca. No paths in the result."""

    started = _read_record(directory / "start.json", "run record")
    finished = _read_record(_latest_finish(directory)[1], "run record")
    cleaned = _read_record(directory / "cleanup.json", "run record")
    task_id = directory.name
    entry = {"task_id": task_id, "state": None, "attention": False, "next": None, "reason": None}
    if isinstance(started, dict):
        for key in ("project", "role", "agent_id", "runtime_agent", "dispatch_id", "started_at"):
            if isinstance(started.get(key), str):
                entry[key] = started[key]
    if not isinstance(started, dict):
        entry.update(state="planned_only", attention=True,
                     reason="plan files exist but no start was recorded",
                     next="Check `orca orchestration worker-list`; start again only with a new task id.")
    elif started.get("state") == "start_failed":
        entry.update(state="start_failed", attention=True, reason="Orca did not start the worker",
                     next="Review start.json in the run record; retry with a new task id.")
        if isinstance(started.get("code"), str):
            entry["error_code"] = started["code"]
    elif started.get("state") == "start_unknown":
        entry.update(state="start_unknown", attention=True, reason="the start result is unknown",
                     next="Check `orca orchestration worker-list` before doing anything else.")
    elif started.get("state") != "started":
        entry.update(state="invalid_record", attention=True, reason="start.json has an unknown state")
    elif not isinstance(finished, dict):
        entry.update(state="running", next=None)
    else:
        entry["finished_at"] = finished.get("finished_at") if isinstance(finished.get("finished_at"), str) else None
        entry["result_status"] = finished.get("status") if isinstance(finished.get("status"), str) else None
        summary = cleaned.get("cleanup") if isinstance(cleaned, dict) else finished.get("cleanup")
        summary = summary if isinstance(summary, dict) else {}
        entry["cleanup"] = {key: summary.get(key) for key in
                            ("released", "worktree", "reason", "initial_branch", "initial_branch_reason")
                            if key in summary}
        if finished.get("accepted") is not True:
            entry.update(state="not_accepted", attention=True,
                         reason="the result was not accepted; nothing was cleaned up",
                         next=f"Fix the report, then run: python -m agent_runtime delegate finish --task-id {task_id} --report <report>")
        elif isinstance(cleaned, dict) or _cleanup_is_final(summary):
            entry["state"] = "done"
        elif summary.get("mode") == "keep":
            entry.update(state="done_kept", reason="cleanup was disabled with --cleanup keep")
        else:
            entry.update(state="cleanup_incomplete", attention=True,
                         reason=summary.get("reason") or summary.get("initial_branch_reason")
                         or "no cleanup result was recorded",
                         next=f"python -m agent_runtime delegate cleanup --task-id {task_id}")
    return entry


def status(args, *, timeout: float = ORCA_TIMEOUT_SECONDS) -> dict:
    root = runs_directory()
    if getattr(args, "task_id", None):
        directories = [_task_directory(args.task_id)]
        if not directories[0].is_dir():
            raise DelegateError("no run record for this task id")
    else:
        directories = sorted((child for child in root.iterdir() if child.is_dir() and not child.is_symlink()
                              and _TASK_ID_RE.fullmatch(child.name)), key=lambda child: child.name, reverse=True) \
            if root.is_dir() else []
    orca = None
    orca_state = "skipped" if getattr(args, "offline", False) else "not_needed"
    runs = []
    for directory in directories:
        try:
            entry = _run_state(directory)
        except DelegateError as exc:
            runs.append({"task_id": directory.name, "state": "unreadable", "attention": True, "next": None,
                         "reason": str(exc)})
            continue
        if entry["state"] == "running" and not getattr(args, "offline", False):
            try:
                if orca is None:
                    orca = resolve_orca(getattr(args, "orca", None))
                facts = dispatch_facts(run_orca(orca, ("orchestration", "worker-show"),
                                                ["--dispatch", entry["dispatch_id"], "--full"], timeout=timeout),
                                       entry["dispatch_id"])
                orca_state = "available"
                entry["orca_facts"] = {key: facts[key] for key in ("outcome", "liveness", "runtime_agent", "settled")}
                if facts["settled"]:
                    entry.update(state="awaiting_finish", attention=True,
                                 reason="the worker has settled but the task was not finished",
                                 next=f"python -m agent_runtime delegate finish --task-id {entry['task_id']} --report <report>")
            except (DelegateError, KeyError) as exc:
                orca_state = "unavailable"
                entry["reason"] = "Orca status unavailable: " + (str(exc) if isinstance(exc, DelegateError) else "invalid record")
        runs.append(entry)
    counts = {}
    for entry in runs:
        counts[entry["state"]] = counts.get(entry["state"], 0) + 1
    return {"runs": runs, "counts": counts, "attention": sum(1 for entry in runs if entry["attention"]),
            "orca": orca_state}


def run(args) -> int:
    try:
        command = {"start": start, "finish": finish, "cleanup": cleanup_task, "status": status}[args.delegate_command]
        output = command(args)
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
