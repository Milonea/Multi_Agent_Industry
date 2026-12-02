"""`delegate finish` against a fake Orca executable; the real Orca is never used."""
import argparse
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from agent_runtime.orca_delegate import (
    DelegateError, cleanup_task, dispatch_facts, finish, receipt_from_facts, resolve_orca, run_orca, start, status,
)
from agent_runtime.orca_dispatch import plan

ROOT = Path(__file__).resolve().parents[1]

# Logs every call and answers from <FAKE_ORCA_DIR>/<command>-<subcommand>.json (else default.json).
FAKE_ORCA = '''import json, os, sys, time
directory = os.environ["FAKE_ORCA_DIR"]
with open(os.path.join(directory, "calls.jsonl"), "a", encoding="utf-8") as stream:
    stream.write(json.dumps(sys.argv[1:]) + "\\n")
time.sleep(float(os.environ.get("FAKE_ORCA_SLEEP", "0")))
response = os.path.join(directory, "-".join(sys.argv[1:3]) + ".json")
if not os.path.exists(response):
    response = os.path.join(directory, "default.json")
with open(response, "rb") as stream:
    sys.stdout.buffer.write(stream.read())
sys.exit(int(os.environ.get("FAKE_ORCA_EXIT", "0")))
'''


def settled_record(agent="codex", outcome="succeeded"):
    return {
        "dispatch": {"id": "ctx_sample01", "taskId": "task_sample01", "status": "completed"},
        "worker": {
            "state": "succeeded",
            "effects": [
                {"kind": "worktree", "action": "created_top_level", "id": "sample-repo::/path/to/sample-worktree"},
                {"kind": "terminal", "role": "agent", "action": "created", "id": "sample-terminal"},
                {"kind": "dispatch_input", "role": "agent", "id": "sample-terminal", "state": "accepted"},
            ],
            "startOptions": {"launch": {"effective": {"agent": agent}}},
        },
        "projection": {"outcome": outcome, "liveness": {"verdict": "exited"}, "stage": {"detail": "settled"},
                       "workspace": {"id": "sample-repo::/path/to/sample-worktree"}},
    }


class DelegateTestBase(unittest.TestCase):
    """Synthetic overlay, request and fake Orca shared by the delegate tests."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        overlay = self.root / "overlay.json"
        overlay.write_text(json.dumps({"schema_version": "1.0", "scope": "personal", "projects": {"sample-project": {
            "owner_agent_id": "implementer", "status": "active", "validation": [["python3", "-V"]],
            "runtime": {"provider": "orca", "agent": "codex", "workspace": "new-top-level"}}}}), encoding="utf-8")
        overlay.chmod(0o600)
        objective = self.root / "objective.txt"
        objective.write_text("Inspect synthetic fixtures", encoding="utf-8")
        env = patch.dict(os.environ, {"MULTI_AGENT_INDUSTRY_PROJECT_OVERLAY": str(overlay),
                                      "MULTI_AGENT_INDUSTRY_PERSONA_SETTINGS": str(self.root / "absent.json"),
                                      "FAKE_ORCA_DIR": str(self.root / "fake"),
                                      "MULTI_AGENT_INDUSTRY_RUNS_DIR": str(self.root / "private" / "runs")})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("ORCA_CLI_COMMAND", None)
        self.request = plan(argparse.Namespace(project="sample-project", role="implementer", agent=None, runtime_agent=None,
                                               objective_file=str(objective), task_id="20261129-sample-task",
                                               output_dir=None, orca_repo_id=None))["request"]
        self.request_path = self.root / "request.json"
        self.request_path.write_text(json.dumps(self.request), encoding="utf-8")
        self.fake = self.root / "fake"
        self.fake.mkdir()
        self.answer("default", {"ok": False})
        self.answer("orchestration-worker-release", {"ok": True, "result": {"state": "released"}})
        self.answer("worktree-rm", {"ok": True, "result": {}})
        script = self.root / "fake_orca.py"
        script.write_text(FAKE_ORCA, encoding="utf-8")
        if os.name == "nt":
            self.orca = self.root / "orca.cmd"
            self.orca.write_text(f'@"{sys.executable}" "{script}" %*\n', encoding="utf-8")
        else:
            self.orca = self.root / "orca"
            self.orca.write_text(f"#!{sys.executable}\n" + FAKE_ORCA, encoding="utf-8")
            self.orca.chmod(0o755)
        self.respond(settled_record())

    def answer(self, key, payload):
        text = payload if isinstance(payload, str) else json.dumps(payload)
        (self.fake / f"{key}.json").write_text(text, encoding="utf-8")

    def respond(self, record, ok=True):
        self.answer("orchestration-worker-show", {"ok": ok, "result": record})

    def calls(self, key=None):
        log = self.fake / "calls.jsonl"
        lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
        return [argv for argv in map(json.loads, lines) if key is None or "-".join(argv[:2]) == key]

    def report(self, **changes):
        report = {k: deepcopy(self.request[k]) for k in
                  ("contract_version", "task_id", "route_id", "agent_id", "runtime_agent", "project_root", "scope")}
        report.update(status="completed", summary="Synthetic check ran.", changed_files=[], commands_run=["python3 -V"],
                      validation={"passed": ["python3 -V"], "failed": [], "not_run": []},
                      risks_or_side_effects=[], remaining_work=[], evidence=["python3 -V exited 0"])
        report.update(changes)
        path = self.root / "report.json"
        path.write_text(json.dumps(report), encoding="utf-8")
        return str(path)

    def args(self, **changes):
        values = dict(request=str(self.request_path), dispatch="ctx_sample01", report=self.report(), orca=str(self.orca))
        values.update(changes)
        return argparse.Namespace(**values)


class DelegateFinishTests(DelegateTestBase):
    def test_cli_masks_shared_summary_and_evidence(self):
        private_values = (
            "sk-" + "Synthetic0123456789" * 2, "ghp_syntheticOnly0123456789",
            "/Users/example-person/private/check.txt",
            "/home/example-person/private/check.txt",
            r"C:\Users\example-person\private\check.txt",
            '"/Users/example-person/My Projects/check.txt"',
            "'/home/example-person/Shared Dir/check list.txt'",
            "orca:dispatch:sk-" + "Forged0123456789" * 2,
        )
        dispatch_id = "sk-" + "Dispatch0123456789" * 2
        record = settled_record()
        record["dispatch"]["id"] = dispatch_id
        self.respond(record)
        public_values = ("SK-42", "docs/sk-guide.md", "https://example.org/home/guide")
        text = "Synthetic check passed: " + " | ".join(private_values + public_values)
        report = self.report(summary=text, evidence=[text])
        original = Path(report).read_bytes()
        result = subprocess.run(
            [sys.executable, "-m", "agent_runtime", "delegate", "finish",
             "--request", str(self.request_path), "--dispatch", dispatch_id,
             "--report", report, "--orca", str(self.orca), "--cleanup", "keep"],
            cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        output = json.loads(result.stdout)
        self.assertTrue(output["accepted"])
        self.assertTrue(output["valid_report"])
        self.assertEqual(output["result"]["status"], "completed")
        self.assertIn("Synthetic check passed", output["result"]["summary"])
        # Only the receipt-verified reference keeps the token-shaped dispatch id.
        self.assertEqual(output["result"]["evidence"][-1], "orca:dispatch:" + dispatch_id)
        self.assertEqual(output["result"]["summary"].count(dispatch_id), 0)
        for leaked in ("Forged0123456789", "My Projects", "Shared Dir", "check list"):
            self.assertNotIn(leaked, result.stdout + result.stderr)
        self.assertIn('"[REDACTED]"', output["result"]["summary"])
        self.assertIn("'[REDACTED]'", output["result"]["summary"])
        self.assertIn("orca:dispatch:[REDACTED]", output["result"]["summary"])
        for value in public_values:
            self.assertIn(value, output["result"]["summary"])
            self.assertIn(value, output["result"]["evidence"][0])
        for value in private_values:
            self.assertNotIn(value, result.stdout + result.stderr)
        self.assertNotIn("example-person", result.stdout + result.stderr)
        self.assertEqual(output["result"]["summary"].count("[REDACTED]"), len(private_values))
        self.assertEqual(output["result"]["evidence"][0], output["result"]["summary"])
        self.assertEqual(Path(report).read_bytes(), original)

    def test_accepts_from_orca_facts_with_allow_listed_argv(self):
        output = finish(self.args())
        self.assertTrue(output["accepted"])
        self.assertTrue(output["valid_report"])
        self.assertEqual(output["result"]["status"], "completed")
        self.assertEqual(output["orca_facts"], {"outcome": "succeeded", "liveness": "exited", "runtime_agent": "codex",
                                                "runtime_executed": True, "settled": True})
        argv = self.calls("orchestration-worker-show")[0]
        self.assertEqual(argv, ["orchestration", "worker-show", "--environment", "local",
                                "--dispatch", "ctx_sample01", "--full", "--json"])
        self.assertNotIn("/path/to/sample-worktree", json.dumps(output))

    def test_launched_agent_must_match_request(self):
        self.respond(settled_record(agent="claude"))
        output = finish(self.args())
        self.assertFalse(output["accepted"])
        self.assertFalse(output["valid_report"])
        self.assertEqual(output["reason"], "runtime agent launched by Orca does not match the request")

    def test_outcomes_never_promote_without_orca_evidence(self):
        self.respond(settled_record(outcome="failed"))
        self.assertEqual(finish(self.args())["result"]["status"], "failed")
        self.respond(settled_record(outcome="cancelled"))
        output = finish(self.args())
        # An unrecognised outcome is held as blocked; the report may be attributed, never completed.
        self.assertEqual(output["result"]["status"], "blocked")
        self.assertEqual(output["handoff_status"], "blocked")
        record = settled_record()
        record["worker"]["effects"] = record["worker"]["effects"][:1]  # no agent terminal was created
        self.respond(record)
        output = finish(self.args())
        self.assertFalse(output["orca_facts"]["runtime_executed"])
        self.assertFalse(output["accepted"])

    def test_refusals(self):
        record = settled_record()
        record["dispatch"]["status"] = "running"
        record["projection"]["stage"]["detail"] = "working"
        self.respond(record)
        with self.assertRaisesRegex(DelegateError, "not settled"):
            finish(self.args())
        self.respond(settled_record())
        with self.assertRaisesRegex(DelegateError, "does not match the requested dispatch"):
            finish(self.args(dispatch="ctx_other"))
        with self.assertRaisesRegex(DelegateError, "invalid dispatch"):
            finish(self.args(dispatch="ctx bad;rm"))
        self.respond(settled_record(), ok=False)
        with self.assertRaisesRegex(DelegateError, "refused"):
            finish(self.args())
        self.answer("orchestration-worker-show", "not json")
        with self.assertRaisesRegex(DelegateError, "invalid JSON"):
            finish(self.args())

    def test_orca_resolution_and_allow_list(self):
        with self.assertRaisesRegex(DelegateError, "not configured"):
            resolve_orca(None)
        with self.assertRaisesRegex(DelegateError, "absolute"):
            resolve_orca("orca")
        with self.assertRaisesRegex(DelegateError, "not found"):
            resolve_orca(str(self.root / "missing-orca"))
        with patch.dict(os.environ, {"ORCA_CLI_COMMAND": str(self.orca)}):
            self.assertEqual(resolve_orca(None), self.orca)
        for subcommand in (("orchestration", "worker-stop"), ("orchestration", "reset"), ("orchestration", "send"), ("worktree", "create")):
            with self.subTest(subcommand=subcommand), self.assertRaisesRegex(DelegateError, "not allowed"):
                run_orca(self.orca, subcommand, [])
        with patch.dict(os.environ, {"FAKE_ORCA_SLEEP": "5"}), self.assertRaisesRegex(DelegateError, "in time"):
            run_orca(self.orca, ("orchestration", "worker-show"), ["--dispatch", "ctx_sample01"], timeout=0.5)

    def test_facts_and_receipt_are_path_free(self):
        facts = dispatch_facts(settled_record(), "ctx_sample01")
        self.assertNotIn("/path/to", json.dumps(facts))
        self.assertEqual(receipt_from_facts(facts), {"taskId": "task_sample01", "dispatchId": "ctx_sample01",
                                                     "filesModified": [], "runtime_executed": True, "outcome": "succeeded"})

    def test_cli_refusal_is_redacted(self):
        result = subprocess.run([sys.executable, "-m", "agent_runtime", "delegate", "finish", "--request",
                                 str(self.request_path), "--dispatch", "ctx_sample01", "--orca", str(self.root / "nope")],
                                cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=False)
        self.assertEqual(result.returncode, 1)
        self.assertIn("Command refused: Orca executable not found", result.stderr)
        self.assertNotIn(str(self.root), result.stderr)


class DelegateStartTests(DelegateTestBase):

    def prepare_refinish(self):
        self.start_response({"ok": True, "result": {"dispatchId": "ctx_sample01", "taskId": "task_sample01"}})
        start(self.start_args())
        self.request = json.loads((self.run_dir() / "delegation-request.json").read_text(encoding="utf-8"))

    def refinish(self, **changes):
        values = dict(task_id="20261129-start-task", request=None, dispatch=None,
                      report=changes["report"] if "report" in changes else self.report(),
                      orca=str(self.orca), cleanup="keep")
        values.update(changes)
        return finish(argparse.Namespace(**values))

    def test_rejected_report_can_be_corrected_without_overwriting_history(self):
        self.prepare_refinish()
        self.assertFalse(self.refinish(report=self.report(scope={"include": [], "exclude": []}))["accepted"])
        original = (self.run_dir() / "finish.json").read_bytes()
        self.assertTrue(self.refinish()["accepted"])
        self.assertEqual((self.run_dir() / "finish.json").read_bytes(), original)
        latest = json.loads((self.run_dir() / "finish-2.json").read_text(encoding="utf-8"))
        self.assertTrue(latest["accepted"])
        with self.assertRaisesRegex(DelegateError, "already finished"):
            self.refinish()

    def test_refinish_requires_report_and_limits_total_attempts(self):
        self.prepare_refinish()
        self.assertFalse(self.refinish(report=None)["accepted"])
        with self.assertRaisesRegex(DelegateError, "--report is required"):
            self.refinish(report=None)
        for number in range(2, 6):
            self.assertFalse(self.refinish(report=self.report(scope={"include": [], "exclude": []}))["accepted"])
            self.assertTrue((self.run_dir() / f"finish-{number}.json").exists())
        with self.assertRaisesRegex(DelegateError, "maximum finish attempts"):
            self.refinish()
        self.assertFalse((self.run_dir() / "finish-6.json").exists())

    def test_refinish_rechecks_runtime_and_settled_state(self):
        self.prepare_refinish()
        self.refinish(report=None)
        record = settled_record()
        record["dispatch"]["status"] = "running"
        record["projection"]["stage"]["detail"] = "working"
        self.respond(record)
        with self.assertRaisesRegex(DelegateError, "not settled"):
            self.refinish()
        self.assertFalse((self.run_dir() / "finish-2.json").exists())
        self.respond(settled_record(agent="claude"))
        self.assertFalse(self.refinish()["accepted"])

    def test_status_and_cleanup_follow_latest_finish(self):
        self.prepare_refinish()
        self.refinish(report=None)
        args = argparse.Namespace(task_id="20261129-start-task", offline=True, orca=str(self.orca))
        rejected = status(args)["runs"][0]
        self.assertEqual(rejected["state"], "not_accepted")
        self.assertIn("delegate finish --task-id 20261129-start-task --report", rejected["next"])
        with self.assertRaisesRegex(DelegateError, "not accepted"):
            cleanup_task(args)
        self.refinish()
        self.assertEqual(status(args)["runs"][0]["state"], "done_kept")
        with patch("agent_runtime.orca_delegate.cleanup", return_value={"released": True, "worktree": "none"}) as clean:
            cleanup_task(args)
        self.assertTrue(clean.call_args.kwargs["accepted"])

    def test_refinish_runs_automatic_cleanup(self):
        self.prepare_refinish()
        self.refinish(report=None)
        with patch("agent_runtime.orca_delegate.cleanup", return_value={"worktree": "none"}) as clean:
            self.assertTrue(self.refinish(cleanup="auto")["accepted"])
        self.assertTrue(clean.call_args.kwargs["accepted"])
        self.assertEqual(clean.call_args.kwargs["mode"], "auto")

    def start_args(self, **changes):
        values = dict(project="sample-project", role="implementer", agent=None, runtime_agent=None,
                      objective_file=str(self.root / "objective.txt"), task_id="20261129-start-task",
                      orca_repo_id="sample-repo", orca=str(self.orca), execute=True)
        values.update(changes)
        return argparse.Namespace(**values)

    def start_response(self, payload):
        self.answer("orchestration-worker-start", payload)

    def run_dir(self, task_id="20261129-start-task"):
        return self.root / "private" / "runs" / task_id

    def test_dry_run_writes_nothing_and_runs_nothing(self):
        output = start(self.start_args(execute=False, orca=None))
        self.assertFalse(output["executed"])
        self.assertEqual(output["argv"][:3], ["orca", "orchestration", "worker-start"])
        self.assertFalse((self.root / "private").exists())
        self.assertEqual(self.calls("orchestration-worker-start"), [])

    def test_execute_records_and_finish_by_task_id(self):
        self.start_response({"ok": True, "result": {"dispatchId": "ctx_sample01", "taskId": "task_sample01",
                                                    "runId": "run_sample01", "state": "ready"}})
        output = start(self.start_args())
        self.assertEqual((output["executed"], output["dispatch_id"]), (True, "ctx_sample01"))
        directory = self.run_dir()
        self.assertEqual({p.name for p in directory.iterdir()},
                         {"dispatch-plan.json", "delegation-request.json", "task-spec.txt", "start.json"})
        if os.name == "posix":
            self.assertEqual(directory.stat().st_mode & 0o777, 0o700)
            self.assertEqual(directory.parent.stat().st_mode & 0o777, 0o700)
            self.assertEqual((directory / "start.json").stat().st_mode & 0o777, 0o600)
        record = json.loads((directory / "start.json").read_text(encoding="utf-8"))
        self.assertEqual((record["state"], record["dispatch_id"], record["runtime_agent"]), ("started", "ctx_sample01", "codex"))
        argv = self.calls("orchestration-worker-start")[0]
        self.assertEqual(argv[:4], ["orchestration", "worker-start", "--environment", "local"])
        self.assertEqual(argv[-1], "--json")
        self.assertEqual(argv[argv.index("--spec-file") + 1], str(directory / "task-spec.txt"))
        self.assertEqual(argv[argv.index("--repo") + 1], "id:sample-repo")
        with self.assertRaisesRegex(DelegateError, "already exists"):
            start(self.start_args())

        request = json.loads((directory / "delegation-request.json").read_text(encoding="utf-8"))
        self.request = request
        finished = finish(argparse.Namespace(task_id="20261129-start-task", request=None, dispatch=None,
                                             report=self.report(), orca=str(self.orca)))
        self.assertTrue(finished["accepted"])
        summary = json.loads((directory / "finish.json").read_text(encoding="utf-8"))
        self.assertEqual((summary["accepted"], summary["status"]), (True, "completed"))
        with self.assertRaisesRegex(DelegateError, "already finished"):
            finish(argparse.Namespace(task_id="20261129-start-task", request=None, dispatch=None,
                                      report=None, orca=str(self.orca)))

    def test_failed_and_unknown_starts_are_recorded_without_retry(self):
        self.start_response({"ok": False, "error": {"code": "agent_readiness", "failedStage": "launch",
                                                    "message": "synthetic /path/to/detail"}})
        with self.assertRaisesRegex(DelegateError, "did not start the worker \\(agent_readiness\\)") as raised:
            start(self.start_args())
        self.assertEqual(raised.exception.code, "agent_readiness")
        record = json.loads((self.run_dir() / "start.json").read_text(encoding="utf-8"))
        self.assertEqual(record["state"], "start_failed")
        self.assertEqual((record["code"], record["failedStage"]), ("agent_readiness", "launch"))
        self.assertNotIn("/path/to", json.dumps(record))
        with self.assertRaisesRegex(DelegateError, "no started worker"):
            finish(argparse.Namespace(task_id="20261129-start-task", request=None, dispatch=None, report=None,
                                      orca=str(self.orca)))

        self.start_response({"ok": True, "result": {}})
        with patch.dict(os.environ, {"FAKE_ORCA_SLEEP": "5"}), self.assertRaisesRegex(DelegateError, "unknown"):
            start(self.start_args(task_id="20261129-slow-task"), timeout=0.5)
        record = json.loads((self.run_dir("20261129-slow-task") / "start.json").read_text(encoding="utf-8"))
        self.assertEqual(record["state"], "start_unknown")

    def test_start_succeeds_when_workspace_git_metadata_is_unavailable(self):
        missing = self.root / "missing-worktree"
        self.start_response({"ok": True, "result": {"dispatchId": "ctx_sample01", "taskId": "task_sample01",
                                                     "workspace": f"sample-repo::{missing}"}})

        output = start(self.start_args())

        self.assertTrue(output["executed"])
        record = json.loads((self.run_dir() / "start.json").read_text(encoding="utf-8"))
        self.assertNotIn("initial_branch", record)
        self.assertNotIn("git_common_dir", record)

    def test_start_refusals_write_nothing(self):
        with self.assertRaisesRegex(DelegateError, "placeholders"):
            start(self.start_args(orca_repo_id=None))
        with self.assertRaisesRegex(DelegateError, "task id"):
            start(self.start_args(task_id="../escape"))
        with self.assertRaisesRegex(DelegateError, "not configured"):
            start(self.start_args(orca=None))
        self.assertFalse((self.root / "private").exists())
        self.assertEqual(self.calls("orchestration-worker-start"), [])
        with self.assertRaisesRegex(DelegateError, "either --task-id"):
            finish(argparse.Namespace(task_id="20261129-start-task", request="x", dispatch=None, report=None, orca=None))


def git(*arguments, cwd=None):
    return subprocess.run(["git", "-c", "user.name=Sample", "-c", "user.email=sample@example.invalid",
                           "-c", "init.defaultBranch=main", *arguments], cwd=cwd, check=True, capture_output=True,
                          text=True, encoding="utf-8")


class DelegateCleanupTests(DelegateTestBase):
    """Cleanup uses real temporary git repositories and the fake Orca."""

    def default_branch_worktree(self, name, branch):
        origin = self.root / f"{name}-origin.git"
        checkout = self.root / f"{name}-checkout"
        worktree = self.root / f"{name}-worker"
        git("init", "--bare", str(origin))
        git("clone", str(origin), str(checkout))
        (checkout / "README.md").write_text("sample\n", encoding="utf-8")
        git("add", "README.md", cwd=checkout)
        git("commit", "-m", "sample", cwd=checkout)
        git("push", "-u", "origin", "main", cwd=checkout)
        if branch != "main":
            git("branch", branch, cwd=checkout)
            git("push", "-u", "origin", branch, cwd=checkout)
        git("--git-dir", str(origin), "symbolic-ref", "HEAD", f"refs/heads/{branch}")
        git("remote", "set-head", "origin", "--auto", cwd=checkout)
        git("switch", "--detach", cwd=checkout)
        git("worktree", "add", str(worktree), branch, cwd=checkout)
        common = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir",
                          cwd=worktree).stdout.strip())
        return checkout, worktree, common

    def linked_worktree(self, name, *, local_commit=False):
        origin = self.root / f"{name}-origin.git"
        checkout = self.root / f"{name}-checkout"
        worktree = self.root / f"{name}-worker"
        branch = f"sample/{name}"
        git("init", "--bare", str(origin))
        git("clone", str(origin), str(checkout))
        (checkout / "README.md").write_text("sample\n", encoding="utf-8")
        git("add", "README.md", cwd=checkout)
        git("commit", "-m", "sample", cwd=checkout)
        git("push", "-u", "origin", "main", cwd=checkout)
        git("branch", branch, cwd=checkout)
        git("worktree", "add", str(worktree), branch, cwd=checkout)
        if local_commit:
            (worktree / "local.txt").write_text("local only\n", encoding="utf-8")
            git("add", "local.txt", cwd=worktree)
            git("commit", "-m", "local only", cwd=worktree)
        else:
            git("push", "-u", "origin", branch, cwd=worktree)
        common = Path(git("rev-parse", "--path-format=absolute", "--git-common-dir",
                          cwd=worktree).stdout.strip())
        return checkout, worktree, branch, common

    def start_for_worktree(self, task_id, worktree):
        self.answer("orchestration-worker-start", {"ok": True, "result": {
            "dispatchId": "ctx_sample01", "taskId": "task_sample01", "workspace": f"sample-repo::{worktree}"}})
        output = start(argparse.Namespace(project="sample-project", role="implementer", agent=None, runtime_agent=None,
                                          objective_file=str(self.root / "objective.txt"), task_id=task_id,
                                          orca_repo_id="sample-repo", orca=str(self.orca), execute=True))
        directory = self.root / "private" / "runs" / task_id
        self.request = json.loads((directory / "delegation-request.json").read_text(encoding="utf-8"))
        return directory, json.loads((directory / "start.json").read_text(encoding="utf-8")), output

    def finish_started(self, task_id):
        return finish(argparse.Namespace(task_id=task_id, request=None, dispatch=None, report=self.report(),
                                         orca=str(self.orca), cleanup="auto"))

    def respond_for_worktree(self, worktree):
        record = settled_record()
        record["worker"]["effects"][0]["id"] = f"sample-repo::{worktree}"
        self.respond(record)

    def assert_branch(self, checkout, branch, *, exists):
        refs = git("for-each-ref", "--format=%(refname)", f"refs/heads/{branch}", cwd=checkout).stdout.splitlines()
        self.assertEqual(f"refs/heads/{branch}" in refs, exists)

    def worktree(self, *, untracked=False, unpushed=False):
        origin, worktree = self.root / "origin.git", self.root / "worker-worktree"
        git("init", "--bare", str(origin))
        git("clone", str(origin), str(worktree))
        (worktree / "README.md").write_text("sample\n", encoding="utf-8")
        git("add", "README.md", cwd=worktree)
        git("commit", "-m", "sample", cwd=worktree)
        git("push", "origin", "HEAD", cwd=worktree)
        if untracked:
            (worktree / "notes.txt").write_text("left behind\n", encoding="utf-8")
        if unpushed:
            (worktree / "README.md").write_text("changed\n", encoding="utf-8")
            git("commit", "-am", "local only", cwd=worktree)
        record = settled_record()
        record["worker"]["effects"][0]["id"] = f"sample-repo::{worktree}"
        self.respond(record)
        return worktree

    def test_clean_new_worktree_is_released_and_removed(self):
        worktree = self.worktree()
        output = finish(self.args())
        self.assertEqual(output["cleanup"], {"mode": "auto", "released": True, "release_state": "released",
                                             "worktree": "removed", "reason": None,
                                             "initial_branch": "not_recorded",
                                             "initial_branch_reason": "initial branch metadata was not recorded"})
        self.assertEqual(self.calls("orchestration-worker-release")[0],
                         ["orchestration", "worker-release", "--environment", "local", "--dispatch", "ctx_sample01", "--json"])
        self.assertEqual(self.calls("worktree-rm")[0], ["worktree", "rm", "--environment", "local", "--worktree",
                                                        f"path:{worktree}", "--delete-branch", "--json"])
        self.assertNotIn(str(worktree), json.dumps(output))

    def test_remote_initial_branch_is_deleted_and_private_details_are_redacted(self):
        checkout, worktree, branch, common = self.linked_worktree("remote-included")
        task_id = "20261129-initial-remote"
        _, start_record, start_output = self.start_for_worktree(task_id, worktree)
        self.assertEqual((start_record["initial_branch"], Path(start_record["git_common_dir"])), (branch, common))
        self.assertNotIn(branch, json.dumps(start_output))
        self.assertNotIn(str(worktree), json.dumps(start_output))
        self.assertNotIn(str(common), json.dumps(start_output))
        git("worktree", "remove", str(worktree), cwd=checkout)
        self.respond_for_worktree(worktree)

        output = self.finish_started(task_id)

        self.assertEqual((output["cleanup"]["worktree"], output["cleanup"]["initial_branch"]),
                         ("already_removed", "deleted"))
        self.assert_branch(checkout, branch, exists=False)
        rendered = json.dumps(output)
        self.assertNotIn(str(worktree), rendered)
        self.assertNotIn(str(common), rendered)
        self.assertNotIn(branch, rendered)

    def test_repository_main_branch_is_kept(self):
        checkout, worktree, _ = self.default_branch_worktree("default-main", "main")
        task_id = "20261129-initial-main"
        self.start_for_worktree(task_id, worktree)
        git("worktree", "remove", str(worktree), cwd=checkout)
        self.respond_for_worktree(worktree)

        cleanup = self.finish_started(task_id)["cleanup"]

        self.assertEqual((cleanup["worktree"], cleanup["initial_branch"]), ("already_removed", "kept"))
        self.assertEqual(cleanup["initial_branch_reason"], "initial branch is the repository default branch")
        self.assert_branch(checkout, "main", exists=True)

    def test_remote_head_branch_is_kept(self):
        checkout, worktree, _ = self.default_branch_worktree("default-remote-head", "stable")
        task_id = "20261129-initial-remote-head"
        self.start_for_worktree(task_id, worktree)
        git("worktree", "remove", str(worktree), cwd=checkout)
        self.respond_for_worktree(worktree)

        cleanup = self.finish_started(task_id)["cleanup"]

        self.assertEqual(cleanup["initial_branch"], "kept")
        self.assertEqual(cleanup["initial_branch_reason"], "initial branch is the repository default branch")
        self.assert_branch(checkout, "stable", exists=True)

    def test_initial_branch_with_commit_on_no_remote_is_kept(self):
        checkout, worktree, branch, _ = self.linked_worktree("local-only", local_commit=True)
        task_id = "20261129-initial-local"
        self.start_for_worktree(task_id, worktree)
        git("worktree", "remove", str(worktree), cwd=checkout)
        self.respond_for_worktree(worktree)

        cleanup = self.finish_started(task_id)["cleanup"]

        self.assertEqual((cleanup["worktree"], cleanup["initial_branch"]), ("already_removed", "kept"))
        self.assertIn("on no remote", cleanup["initial_branch_reason"])
        self.assert_branch(checkout, branch, exists=True)

        git("push", "-u", "origin", branch, cwd=checkout)
        retried = cleanup_task(argparse.Namespace(task_id=task_id, orca=str(self.orca)))["cleanup"]
        self.assertEqual((retried["worktree"], retried["initial_branch"]), ("already_removed", "deleted"))
        self.assert_branch(checkout, branch, exists=False)

    def test_initial_branch_checked_out_in_another_worktree_is_kept(self):
        checkout, worktree, branch, _ = self.linked_worktree("checked-out")
        task_id = "20261129-initial-checked"
        self.start_for_worktree(task_id, worktree)
        git("worktree", "remove", str(worktree), cwd=checkout)
        other_worktree = self.root / "checked-out-other"
        git("worktree", "add", str(other_worktree), branch, cwd=checkout)
        self.respond_for_worktree(worktree)

        cleanup = self.finish_started(task_id)["cleanup"]

        self.assertEqual((cleanup["worktree"], cleanup["initial_branch"]), ("already_removed", "kept"))
        self.assertIn("checked out", cleanup["initial_branch_reason"])
        self.assert_branch(checkout, branch, exists=True)

    def test_missing_initial_branch_record_is_not_recorded(self):
        worktree = self.worktree()

        cleanup = finish(self.args())["cleanup"]

        self.assertEqual(cleanup["initial_branch"], "not_recorded")
        self.assertIn("not recorded", cleanup["initial_branch_reason"])
        self.assertNotIn(str(worktree), json.dumps(cleanup))

    def test_changes_or_unpushed_commits_keep_the_worktree(self):
        self.worktree(untracked=True)
        cleanup = finish(self.args())["cleanup"]
        self.assertEqual((cleanup["released"], cleanup["worktree"]), (True, "kept"))
        self.assertIn("uncommitted or untracked", cleanup["reason"])
        self.assertEqual(self.calls("worktree-rm"), [])

    def test_unpushed_commits_keep_the_worktree(self):
        self.worktree(unpushed=True)
        cleanup = finish(self.args())["cleanup"]
        self.assertEqual(cleanup["worktree"], "kept")
        self.assertIn("on no remote", cleanup["reason"])
        self.assertEqual(self.calls("worktree-rm"), [])

    def test_nothing_happens_without_acceptance_or_with_keep(self):
        self.worktree()
        self.assertEqual(finish(self.args(cleanup="keep"))["cleanup"]["reason"], "cleanup disabled (--cleanup keep)")
        record = settled_record(agent="claude")
        record["worker"]["effects"][0]["id"] = f"sample-repo::{self.root / 'worker-worktree'}"
        self.respond(record)
        self.assertIn("not accepted", finish(self.args())["cleanup"]["reason"])
        self.assertEqual(self.calls("orchestration-worker-release"), [])
        self.assertEqual(self.calls("worktree-rm"), [])

    def test_unsafe_locations_and_existing_worktrees_are_kept(self):
        for location, expected in ((ROOT, "overlaps"), (ROOT / "docs", "overlaps")):
            record = settled_record()
            record["worker"]["effects"][0]["id"] = f"sample-repo::{location}"
            self.respond(record)
            self.assertIn(expected, finish(self.args())["cleanup"]["reason"])
        worktree = self.worktree()
        previous = os.getcwd()
        os.chdir(worktree)
        try:
            self.assertIn("current directory", finish(self.args())["cleanup"]["reason"])
        finally:
            os.chdir(previous)
        record = settled_record()
        record["worker"]["effects"] = record["worker"]["effects"][1:]  # reused worktree: nothing was created
        self.respond(record)
        self.assertEqual(finish(self.args())["cleanup"]["worktree"], "none")
        self.assertEqual(self.calls("worktree-rm"), [])

    def test_pending_release_is_retried_with_delegate_cleanup(self):
        self.answer("orchestration-worker-start", {"ok": True, "result": {"dispatchId": "ctx_sample01", "taskId": "task_sample01"}})
        start(argparse.Namespace(project="sample-project", role="implementer", agent=None, runtime_agent=None,
                                 objective_file=str(self.root / "objective.txt"), task_id="20261129-clean-task",
                                 orca_repo_id="sample-repo", orca=str(self.orca), execute=True))
        directory = self.root / "private" / "runs" / "20261129-clean-task"
        self.request = json.loads((directory / "delegation-request.json").read_text(encoding="utf-8"))
        self.worktree()
        self.answer("orchestration-worker-release", {"ok": True, "result": {"state": "release_pending"}})
        finished = finish(argparse.Namespace(task_id="20261129-clean-task", request=None, dispatch=None,
                                             report=self.report(), orca=str(self.orca), cleanup="auto"))
        self.assertEqual(finished["cleanup"]["worktree"], "kept")
        self.assertEqual(self.calls("worktree-rm"), [])
        self.answer("orchestration-worker-release", {"ok": True, "result": {"state": "already_released"}})
        retried = cleanup_task(argparse.Namespace(task_id="20261129-clean-task", orca=str(self.orca)))
        self.assertEqual(retried["cleanup"]["worktree"], "removed")
        self.assertTrue((directory / "cleanup.json").exists())
        with self.assertRaisesRegex(DelegateError, "already cleaned up"):
            cleanup_task(argparse.Namespace(task_id="20261129-clean-task", orca=str(self.orca)))


class DelegateStatusTests(DelegateTestBase):
    def make_run(self, task_id, *, start=None, finish=None, cleanup=None):
        directory = self.root / "private" / "runs" / task_id
        directory.mkdir(parents=True)
        for path in (directory.parent, directory):
            path.chmod(0o700)
        (directory / "delegation-request.json").write_text("{}", encoding="utf-8")
        for name, payload in (("start.json", start), ("finish.json", finish), ("cleanup.json", cleanup)):
            if payload is not None:
                (directory / name).write_text(json.dumps(payload), encoding="utf-8")
        for path in directory.iterdir():
            path.chmod(0o600)

    def started(self, **changes):
        record = {"state": "started", "dispatch_id": "ctx_sample01", "project": "sample-project", "role": "implementer",
                  "agent_id": "implementer", "runtime_agent": "codex", "started_at": "2026-11-29T00:00:00Z"}
        record.update(changes)
        return record

    def status(self, **changes):
        values = dict(task_id=None, offline=False, orca=str(self.orca))
        values.update(changes)
        return status(argparse.Namespace(**values))

    def test_empty(self):
        self.assertEqual(self.status(), {"runs": [], "counts": {}, "attention": 0, "orca": "not_needed"})

    def test_states_attention_and_next_commands(self):
        done = {"accepted": True, "status": "completed", "finished_at": "2026-11-29T01:00:00Z",
                "cleanup": {"mode": "auto", "released": True, "release_state": "released", "worktree": "removed", "reason": None}}
        self.make_run("20261129-a-planned")
        self.make_run("20261129-b-failed", start={"state": "start_failed", "code": "agent_readiness"})
        self.make_run("20261129-c-unknown", start={"state": "start_unknown"})
        self.make_run("20261129-d-done", start=self.started(), finish=done)
        self.make_run("20261129-e-pending", start=self.started(), finish=dict(done, cleanup={
            "mode": "auto", "released": False, "release_state": "release_pending", "worktree": "kept",
            "reason": "worker release did not complete; the worktree was kept"}))
        self.make_run("20261129-f-rejected", start=self.started(), finish=dict(done, accepted=False, status="partial"))
        self.make_run("20261129-g-kept", start=self.started(), finish=dict(done, cleanup={"mode": "keep", "worktree": "kept"}))
        self.make_run("20261129-h-retried", start=self.started(), finish=dict(done, cleanup={}),
                      cleanup={"cleanup": {"released": True, "release_state": "already_released", "worktree": "already_removed"}})
        self.make_run("20261129-i-running", start=self.started())
        record = settled_record()
        record["dispatch"]["status"], record["projection"]["stage"]["detail"] = "running", "working"
        self.respond(record)
        output = self.status()
        states = {entry["task_id"]: (entry["state"], entry["attention"]) for entry in output["runs"]}
        self.assertEqual(states, {
            "20261129-a-planned": ("planned_only", True), "20261129-b-failed": ("start_failed", True),
            "20261129-c-unknown": ("start_unknown", True), "20261129-d-done": ("done", False),
            "20261129-e-pending": ("cleanup_incomplete", True), "20261129-f-rejected": ("not_accepted", True),
            "20261129-g-kept": ("done_kept", False), "20261129-h-retried": ("done", False),
            "20261129-i-running": ("running", False)})
        self.assertEqual([entry["task_id"] for entry in output["runs"]][0], "20261129-i-running")  # newest name first
        by_id = {entry["task_id"]: entry for entry in output["runs"]}
        self.assertEqual(by_id["20261129-e-pending"]["next"],
                         "python -m agent_runtime delegate cleanup --task-id 20261129-e-pending")
        self.assertEqual(by_id["20261129-b-failed"]["error_code"], "agent_readiness")
        self.assertEqual((output["attention"], output["orca"]), (5, "available"))
        self.assertEqual(len(self.calls("orchestration-worker-show")), 1)  # only the running task is queried
        self.assertNotIn(str(self.root), json.dumps(output))

    def test_settled_worker_awaits_finish_and_offline_skips_orca(self):
        self.make_run("20261129-settled", start=self.started())
        entry = self.status()["runs"][0]
        self.assertEqual((entry["state"], entry["attention"]), ("awaiting_finish", True))
        self.assertEqual(entry["next"], "python -m agent_runtime delegate finish --task-id 20261129-settled --report <report>")
        offline = self.status(offline=True)
        self.assertEqual((offline["runs"][0]["state"], offline["orca"]), ("running", "skipped"))
        self.assertEqual(len(self.calls("orchestration-worker-show")), 1)
        unavailable = self.status(orca=None)
        self.assertEqual(unavailable["orca"], "unavailable")
        self.assertIn("Orca status unavailable", unavailable["runs"][0]["reason"])

    def test_single_task_and_refusals(self):
        self.make_run("20261129-one", start={"state": "start_unknown"})
        self.make_run("20261129-two", start={"state": "start_unknown"})
        self.assertEqual([entry["task_id"] for entry in self.status(task_id="20261129-one")["runs"]], ["20261129-one"])
        with self.assertRaisesRegex(DelegateError, "no run record"):
            self.status(task_id="20261129-missing")
        with self.assertRaisesRegex(DelegateError, "task id"):
            self.status(task_id="../escape")
        (self.root / "private" / "runs" / "not-a-task").mkdir()
        self.assertEqual(len(self.status()["runs"]), 2)


if __name__ == "__main__":
    unittest.main()
