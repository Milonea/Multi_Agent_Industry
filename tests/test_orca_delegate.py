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
    DelegateError, dispatch_facts, finish, receipt_from_facts, resolve_orca, run_orca,
)
from agent_runtime.orca_dispatch import plan

ROOT = Path(__file__).resolve().parents[1]

FAKE_ORCA = '''import json, os, sys, time
with open(os.environ["FAKE_ORCA_ARGV"], "w", encoding="utf-8") as stream:
    json.dump(sys.argv[1:], stream)
time.sleep(float(os.environ.get("FAKE_ORCA_SLEEP", "0")))
with open(os.environ["FAKE_ORCA_RESPONSE"], "rb") as stream:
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


class DelegateFinishTests(unittest.TestCase):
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
                                      "FAKE_ORCA_ARGV": str(self.root / "argv.json"),
                                      "FAKE_ORCA_RESPONSE": str(self.root / "response.json")})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("ORCA_CLI_COMMAND", None)
        self.request = plan(argparse.Namespace(project="sample-project", role="implementer", agent=None, runtime_agent=None,
                                               objective_file=str(objective), task_id="20261129-sample-task",
                                               output_dir=None, orca_repo_id=None))["request"]
        self.request_path = self.root / "request.json"
        self.request_path.write_text(json.dumps(self.request), encoding="utf-8")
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

    def respond(self, record, ok=True):
        payload = {"ok": ok, "result": record}
        (self.root / "response.json").write_text(json.dumps(payload), encoding="utf-8")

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

    def test_accepts_from_orca_facts_with_allow_listed_argv(self):
        output = finish(self.args())
        self.assertTrue(output["accepted"])
        self.assertTrue(output["valid_report"])
        self.assertEqual(output["result"]["status"], "completed")
        self.assertEqual(output["orca_facts"], {"outcome": "succeeded", "liveness": "exited", "runtime_agent": "codex",
                                                "runtime_executed": True, "settled": True})
        argv = json.loads((self.root / "argv.json").read_text(encoding="utf-8"))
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
        (self.root / "response.json").write_text("not json", encoding="utf-8")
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
        with self.assertRaisesRegex(DelegateError, "not allowed"):
            run_orca(self.orca, ("orchestration", "worker-start"), [])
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


if __name__ == "__main__":
    unittest.main()
