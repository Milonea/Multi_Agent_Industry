"""MAI operations layer (queue, dispatcher, approvals, memory, reports, scheduler).

All tests here use a fake executor (MOCK). They prove queue/dispatch logic only and
do not show that a real Orca worker ran; real Orca checks are manual (docs/operations.md).
"""
import argparse
import datetime
import io
import contextlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from agent_runtime.ops.approvals import ApprovalQueue
from agent_runtime.ops.config import OpsConfigError, load_config, parse_config
from agent_runtime.ops.dispatcher import classify_query, plan_request
from agent_runtime.ops.memory import Memory
from agent_runtime.ops.report import daily_report, status_report
from agent_runtime.ops.scheduler import Executor, OrcaExecutor, Scheduler
from agent_runtime.ops.store import Store, StoreError
from agent_runtime.ops.tasks import TaskQueue
from agent_runtime.orca_dispatch import load_registry

ROOT = Path(__file__).resolve().parents[1]

CONFIG = {
    "schema_version": "1.0",
    "limits": {"max_workers": 2, "max_retries": 2, "backoff_seconds": [0]},
    "main_agents": ["sample-lead"],
    "agents": {
        "sample-lead": {"display_name": "리드", "role": "coordinator", "main_session": True},
        "sample-dev": {"display_name": "데브", "aliases": ["Dev"], "role": "implementer", "skills": ["트래커"],
                       "default_runtime": "claude", "persona_profile": "sample-dev-style"},
        "sample-qa": {"display_name": "큐에이", "role": "validator", "skills": ["테스트"], "default_runtime": "codex"},
        "sample-writer": {"display_name": "라이터", "role": "documentation_specialist", "skills": ["문서"]},
        "sample-finance": {"display_name": "회계", "role": "researcher", "skills": ["가계부", "예산"],
                           "projects": ["sample-tracker"]},
    },
    "projects": {
        "sample-tracker": {"aliases": ["트래커 앱"], "orca_repo_id": "repo1"},
        "sample-site": {"aliases": ["사이트"], "orca_repo_id": "repo2"},
    },
}
ORCA_PROJECTS = {"sample-tracker", "sample-site"}


class FakeExecutor(Executor):
    name = "fake"

    def __init__(self):
        self.started, self.outcomes, self.start_results = [], {}, []

    def start(self, task, objective, attempt, runtime, orca_repo_id):
        self.started.append({"task": task["id"], "project": task["project"], "runtime": runtime,
                             "persona_profile": task.get("persona_profile"), "base_branch": task.get("base_branch"),
                             "attempt": attempt, "repo": orca_repo_id, "objective": objective})
        if self.start_results:
            return self.start_results.pop(0)
        return {"ok": True, "dispatch_id": "ctx_" + task["id"].replace("-", "_"),
                "delegate_task_id": f"{task['id']}-a{attempt}"}

    def branch_of(self, task):
        return "work/" + task["delegate_task_id"]

    def poll(self, task):
        outcome = self.outcomes.get(task["id"])
        return {"available": True, "settled": outcome is not None, "outcome": outcome}

    def finish(self, task, report_path):
        accepted = Path(report_path).read_text(encoding="utf-8").strip() == "ok"
        return {"accepted": accepted, "result": {"status": "completed" if accepted else "partial",
                                                 "summary": "트래커 갱신 완료"},
                "reason": None if accepted else "report rejected"}


class OpsTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / "ops"
        self.registry = load_registry()
        self.config = parse_config(json.loads(json.dumps(CONFIG)), self.registry)
        self.open()

    def open(self):
        self.store = Store(self.dir)
        self.queue = TaskQueue(self.store)
        self.approvals = ApprovalQueue(self.store, self.queue)
        self.memory = Memory(self.dir)
        self.executor = FakeExecutor()
        self.scheduler = Scheduler(self.store, self.queue, self.config, self.executor, self.memory)

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def enqueue(self, text):
        plan = plan_request(text, self.config, orca_projects=ORCA_PROJECTS)
        created = []
        for spec in plan.tasks:
            depends = [created[i]["id"] for i in spec.depends_on_index]
            task = self.queue.create(title=spec.title, objective=spec.objective, agent_id=spec.agent_id,
                                     role=spec.role, project=spec.project, runtime=spec.runtime,
                                     execution=spec.execution, depends_on=depends,
                                     max_retries=self.config.limits["max_retries"])
            if spec.approval_categories:
                self.approvals.request(task["id"], ",".join(spec.approval_categories), "test")
            created.append(self.queue.get(task["id"]))
        return plan, created

    def report(self, text):
        path = Path(self.tmp.name) / "report.json"
        path.write_text(text, encoding="utf-8")
        return str(path)


class DispatcherTests(OpsTestCase):
    def test_explicit_agent_and_project_alias(self):
        plan = plan_request("데브에게 트래커 앱을 업데이트하라고 해줘", self.config, orca_projects=ORCA_PROJECTS)
        self.assertEqual(len(plan.tasks), 1)
        spec = plan.tasks[0]
        self.assertEqual((spec.agent_id, spec.project, spec.execution, spec.runtime),
                         ("sample-dev", "sample-tracker", "orca", "claude"))

    def test_skill_match_without_name(self):
        spec = plan_request("이번 달 가계부를 검토해줘", self.config, orca_projects=ORCA_PROJECTS).tasks[0]
        self.assertEqual(spec.agent_id, "sample-finance")
        self.assertEqual(spec.execution, "main")  # no project → main session

    def test_multi_word_skill_matches_inflected_clause(self):
        config = parse_config(dict(json.loads(json.dumps(CONFIG)), agents={
            "sample-video": {"display_name": "비디오", "role": "implementer", "skills": ["영상"]},
            "sample-builder": {"display_name": "빌더", "role": "implementer", "skills": ["기능 구현"]},
            "sample-qa": {"display_name": "큐에이", "role": "validator", "skills": ["검증"]}}, main_agents=[]),
            self.registry)
        plan = plan_request("트래커 앱 기능을 구현하고 교차 검증해줘", config, orca_projects=ORCA_PROJECTS)
        self.assertEqual([t.agent_id for t in plan.tasks], ["sample-builder", "sample-qa"])

    def test_queries(self):
        self.assertEqual(classify_query("지금 학생들이 무슨 일을 하고 있는지 알려줘"), "status")
        self.assertEqual(classify_query("오늘 완료된 업무를 보고해줘"), "daily_report")
        self.assertEqual(classify_query("오늘 처리해야 하는 업무를 정리해줘"), "plan_today")
        self.assertEqual(plan_request("지금 무슨 일을 하고 있어?", self.config, orca_projects=set()).intent, "status")

    def test_multiple_agents_split(self):
        plan = plan_request("데브에게 트래커 앱 버그를 고치라고 하고, 라이터에게 사이트 문서를 정리하라고 해줘",
                            self.config, orca_projects=ORCA_PROJECTS)
        self.assertEqual([t.agent_id for t in plan.tasks], ["sample-dev", "sample-writer"])
        self.assertEqual([t.project for t in plan.tasks], ["sample-tracker", "sample-site"])

    def test_cross_model_implement_then_verify(self):
        plan = plan_request("트래커 앱 기능을 구현하고 교차 검증해줘", self.config, orca_projects=ORCA_PROJECTS)
        self.assertEqual([t.role for t in plan.tasks], ["implementer", "validator"])
        self.assertNotEqual(plan.tasks[0].runtime, plan.tasks[1].runtime)
        self.assertEqual(plan.tasks[1].depends_on_index, [0])

    def test_project_permission_falls_back_to_main(self):
        spec = plan_request("회계에게 사이트 예산을 검토하라고 해줘", self.config, orca_projects=ORCA_PROJECTS)
        self.assertIsNone(spec.tasks[0].project)
        self.assertTrue(spec.notes)

    def test_approval_detection(self):
        spec = plan_request("데브에게 유료 구독을 결제하라고 해줘", self.config, orca_projects=ORCA_PROJECTS).tasks[0]
        self.assertIn("payment", spec.approval_categories)


class SchedulerScenarioTests(OpsTestCase):
    def test_a_single_agent_roundtrip(self):
        _, (task,) = self.enqueue("데브에게 트래커 앱을 업데이트하라고 해줘")
        summary = self.scheduler.tick()
        self.assertEqual(summary["started"], [task["id"]])
        self.assertEqual(self.executor.started[0]["repo"], "repo1")
        self.assertEqual(self.executor.started[0]["persona_profile"], "sample-dev-style")
        self.assertEqual(self.queue.get(task["id"])["status"], "running")
        self.executor.outcomes[task["id"]] = "succeeded"
        self.scheduler.tick(reconcile=True)
        self.assertEqual(self.queue.get(task["id"])["status"], "reviewing")
        done = self.scheduler.finish(task["id"], self.report("ok"))
        self.assertEqual(done["status"], "completed")
        self.assertTrue(self.memory.entries("agent", "sample-dev"))

    def test_rejected_report_keeps_reviewing(self):
        _, (task,) = self.enqueue("데브에게 트래커 앱을 업데이트하라고 해줘")
        self.scheduler.tick()
        self.executor.outcomes[task["id"]] = "succeeded"
        self.scheduler.tick(reconcile=True)
        self.assertEqual(self.scheduler.finish(task["id"], self.report("bad"))["status"], "reviewing")

    def test_b_parallel_two_projects(self):
        _, tasks = self.enqueue("데브에게 트래커 앱 버그를 고치라고 하고, 라이터에게 사이트 문서를 정리하라고 해줘")
        summary = self.scheduler.tick()
        self.assertEqual(sorted(summary["started"]), sorted(t["id"] for t in tasks))
        self.assertEqual({s["project"] for s in self.executor.started}, {"sample-tracker", "sample-site"})

    def test_c_and_dependency_gating(self):
        _, (impl, verify) = self.enqueue("트래커 앱 기능을 구현하고 교차 검증해줘")
        self.assertEqual(self.scheduler.tick()["started"], [impl["id"]])
        self.assertEqual(self.queue.get(verify["id"])["status"], "pending")
        self.executor.outcomes[impl["id"]] = "succeeded"
        self.scheduler.tick()
        self.scheduler.finish(impl["id"], self.report("ok"))
        summary = self.scheduler.tick()
        self.assertEqual(summary["started"], [verify["id"]])
        runtimes = [s["runtime"] for s in self.executor.started]
        self.assertEqual(runtimes, ["claude", "codex"])
        # the verifier starts from the implementer's branch, not from the default branch
        self.assertIsNone(self.executor.started[0]["base_branch"])
        self.assertEqual(self.executor.started[1]["base_branch"], f"work/{impl['id']}-a1")

    def test_dependency_failure_blocks(self):
        _, (impl, verify) = self.enqueue("트래커 앱 기능을 구현하고 교차 검증해줘")
        self.queue.transition(impl["id"], "cancelled")
        self.scheduler.tick()
        self.assertEqual(self.queue.get(verify["id"])["status"], "blocked")

    def test_e_retry_backoff_and_limit(self):
        _, (task,) = self.enqueue("데브에게 트래커 앱을 업데이트하라고 해줘")
        self.executor.start_results = [{"ok": False, "reason": "Orca did not start the worker"}] * 3
        self.scheduler.tick()
        self.assertEqual(self.queue.get(task["id"])["status"], "assigned")
        self.scheduler.tick()
        failed = self.queue.get(task["id"])
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["attempts"], 2)
        # second attempt used the fallback runtime
        self.assertEqual([s["runtime"] for s in self.executor.started], ["claude", "codex"])

    def test_e_unknown_start_blocks_without_retry(self):
        _, (task,) = self.enqueue("데브에게 트래커 앱을 업데이트하라고 해줘")
        self.executor.start_results = [{"ok": False, "unknown": True, "reason": "worker start result is unknown"}]
        self.scheduler.tick()
        self.assertEqual(self.queue.get(task["id"])["status"], "blocked")
        self.scheduler.tick()
        self.assertEqual(len(self.executor.started), 1)

    def test_e_worker_failure_retries(self):
        _, (task,) = self.enqueue("데브에게 트래커 앱을 업데이트하라고 해줘")
        self.scheduler.tick()
        self.executor.outcomes[task["id"]] = "failed"
        summary = self.scheduler.tick(reconcile=True)
        self.assertIn(task["id"], summary["retried"] + summary["started"])
        self.assertEqual(self.queue.get(task["id"])["attempts"], 2)

    def test_default_tick_does_not_query_running_workers(self):
        _, (task,) = self.enqueue("데브에게 트래커 앱을 업데이트하라고 해줘")
        self.scheduler.tick()
        self.executor.outcomes[task["id"]] = "succeeded"
        polled = []
        original = self.executor.poll
        self.executor.poll = lambda t: polled.append(t["id"]) or original(t)
        self.assertEqual(self.scheduler.tick()["settled"], [])
        self.assertEqual(polled, [])
        self.assertEqual(self.queue.get(task["id"])["status"], "running")
        self.assertEqual(self.scheduler.tick(reconcile=True)["settled"], [task["id"]])
        self.assertEqual(polled, [task["id"]])

    def test_e_start_outside_orca_session_blocks_without_using_attempt(self):
        _, (task,) = self.enqueue("데브에게 트래커 앱을 업데이트하라고 해줘")
        self.executor.start_results = [{"ok": False, "blocked": True, "code": "no_active_sender_terminal",
                                        "reason": "Orca 터미널 밖"}]
        summary = self.scheduler.tick()
        blocked = self.queue.get(task["id"])
        self.assertEqual(summary["blocked"], [task["id"]])
        self.assertEqual((blocked["status"], blocked["attempts"], blocked["delegate_task_id"]), ("blocked", 0, None))
        self.scheduler.tick()
        self.assertEqual(len(self.executor.started), 1)  # no automatic retry from the wrong place

    def test_e_crash_without_start_record_is_blocked(self):
        _, (task,) = self.enqueue("데브에게 트래커 앱을 업데이트하라고 해줘")
        self.queue.transition(task["id"], "assigned")
        self.queue.transition(task["id"], "running")
        self.scheduler.tick(reconcile=True)
        self.assertEqual(self.queue.get(task["id"])["status"], "blocked")

    def test_f_state_survives_restart(self):
        _, (task,) = self.enqueue("데브에게 트래커 앱을 업데이트하라고 해줘")
        self.scheduler.tick()
        self.store.close()
        self.open()
        again = self.queue.get(task["id"])
        self.assertEqual(again["status"], "running")
        self.assertTrue(self.store.events(task_id=task["id"]))
        self.assertEqual(self.scheduler.tick()["started"], [])  # no duplicate start

    def test_i_concurrency_limit_queues_excess(self):
        for project in ("트래커 앱", "사이트", "트래커 앱"):
            self.enqueue(f"데브에게 {project} 기능을 구현하라고 해줘")
        self.config.agents["sample-dev"] = self.config.agents["sample-dev"].__class__(
            **dict(vars(self.config.agents["sample-dev"]), max_concurrent=3))
        summary = self.scheduler.tick()
        self.assertEqual(len(summary["started"]), 2)
        self.assertEqual(len(summary["queued"]), 1)

    def test_same_project_is_serialized(self):
        self.enqueue("데브에게 트래커 앱 기능 A를 구현하라고 해줘")
        self.enqueue("큐에이에게 트래커 앱 테스트를 하라고 해줘")
        summary = self.scheduler.tick()
        self.assertEqual(len(summary["started"]), 1)
        self.assertEqual(summary["queued"][0]["reason"], "같은 프로젝트 작업 순차 실행")

    def test_approval_does_not_block_others(self):
        _, (paid,) = self.enqueue("데브에게 트래커 앱 유료 플랜을 결제하라고 해줘")
        _, (free,) = self.enqueue("라이터에게 사이트 문서를 정리하라고 해줘")
        summary = self.scheduler.tick()
        self.assertEqual(summary["started"], [free["id"]])
        self.assertEqual(self.queue.get(paid["id"])["status"], "awaiting_approval")
        approval = self.approvals.pending()[0]
        self.assertEqual(self.approvals.decide(approval["id"], True)["status"], "pending")

    def test_reject_cancels(self):
        _, (paid,) = self.enqueue("데브에게 트래커 앱 유료 플랜을 결제하라고 해줘")
        approval = self.approvals.pending()[0]
        self.assertEqual(self.approvals.decide(approval["id"], False)["status"], "cancelled")

    def test_idempotency_key(self):
        first = self.queue.create(title="t", objective="o", idempotency_key="k1")
        second = self.queue.create(title="t", objective="o", idempotency_key="k1")
        self.assertEqual(first["id"], second["id"])

    def test_invalid_transition_refused(self):
        task = self.queue.create(title="t", objective="o")
        self.queue.transition(task["id"], "cancelled")
        with self.assertRaises(StoreError):
            self.queue.transition(task["id"], "running")

    def test_j_daily_report_and_status(self):
        _, (task,) = self.enqueue("데브에게 트래커 앱을 업데이트하라고 해줘")
        self.enqueue("데브에게 트래커 앱 유료 플랜을 결제하라고 해줘")
        self.scheduler.tick()
        self.executor.outcomes[task["id"]] = "succeeded"
        self.scheduler.tick(reconcile=True)
        self.scheduler.finish(task["id"], self.report("ok"))
        self.queue.add_artifacts(task["id"], [{"kind": "pr", "ref": "#1"}])
        failed = self.queue.create(title="실패 업무", objective="x", agent_id="sample-qa")
        self.queue.transition(failed["id"], "assigned")
        self.queue.transition(failed["id"], "failed", failure_reason="test")
        text = daily_report(self.queue, self.approvals, self.config)
        for heading in ("오늘 완료한 업무", "학생(에이전트)별 활동", "수정된 프로젝트", "커밋 및 PR",
                        "테스트·검증 결과", "미해결 문제", "확인이 필요한 사항", "다음 작업 권장 사항"):
            self.assertIn(heading, text)
        self.assertIn("pr: #1", text)
        self.assertIn("데브", text)
        self.assertIn("실패 업무", text)
        self.assertIn("승인", status_report(self.queue, self.approvals, self.config))

    def test_memory_selection_is_bounded(self):
        for index in range(30):
            self.memory.add("project", "sample-tracker", f"트래커 결정 {index} " + "x" * 200, kind="note")
        self.memory.add("user", "default", "사용자는 한국어 보고를 선호", kind="rule")
        picked = self.memory.select("트래커 업데이트", project="sample-tracker", limit=5)
        self.assertLessEqual(len(picked), 5)
        self.assertTrue(any(e["scope"] == "user" for e in picked))


class ConfigTests(unittest.TestCase):
    def setUp(self):
        self.registry = load_registry()

    def test_unknown_role_refused(self):
        bad = json.loads(json.dumps(CONFIG))
        bad["agents"]["sample-dev"]["role"] = "wizard"
        with self.assertRaises(OpsConfigError):
            parse_config(bad, self.registry)

    def test_missing_file_uses_registry_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            config = load_config(self.registry, Path(tmp) / "none.json")
        self.assertEqual(config.source, "defaults")
        self.assertIn("implementer", config.agents)

    def test_shipped_example_is_valid_and_synthetic(self):
        raw = json.loads((ROOT / ".agents/ops-config.example.json").read_text(encoding="utf-8"))
        config = parse_config(raw, self.registry)
        for agent_id in config.agents:
            self.assertTrue(agent_id.startswith("sample-"), agent_id)
        for project_id in config.projects:
            self.assertTrue(project_id.startswith("sample-"), project_id)

    def test_store_refuses_repository_directory(self):
        with self.assertRaises(StoreError):
            Store(ROOT / "ops-data")


class CliEvidenceTests(unittest.TestCase):
    def run_mai(self, *argv):
        from agent_runtime.cli import main
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = main(["mai", "--json", *argv])
        return code, out.getvalue()

    def test_artifacts_recorded_on_complete_and_after_finish(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "MULTI_AGENT_INDUSTRY_OPS_DIR": str(Path(tmp) / "ops"),
                "MULTI_AGENT_INDUSTRY_OPS_CONFIG": str(Path(tmp) / "absent-ops.json"),
                "MULTI_AGENT_INDUSTRY_PROJECT_OVERLAY": str(Path(tmp) / "absent-overlay.json")}):
            code, out = self.run_mai("submit", "--agent", "coordinator", "--execution", "main", "--objective", "x")
            task_id = json.loads(out)["id"]
            self.run_mai("claim", task_id)
            code, out = self.run_mai("complete", task_id, "--summary", "done", "--artifact", "pr=#5")
            self.assertEqual(json.loads(out)["artifacts"], [{"kind": "pr", "ref": "#5"}])
            code, out = self.run_mai("artifact", task_id, "--artifact", "merge=abc1234")
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out)["artifacts"][-1], {"kind": "merge", "ref": "abc1234"})


class OrcaExecutorWiringTests(unittest.TestCase):
    """Checks the arguments handed to the existing delegate commands (no Orca run)."""

    def test_start_arguments(self):
        captured = {}

        def fake_start(args):
            captured.update(vars(args))
            return {"executed": True, "dispatch_id": "ctx_1"}

        with tempfile.TemporaryDirectory() as tmp, patch("agent_runtime.orca_delegate.start", fake_start):
            executor = OrcaExecutor(Path(tmp), "/abs/orca")
            result = executor.start({"id": "20260101-x-1", "project": "p", "role": "implementer"},
                                    "do it", 1, "codex", "repo1")
            self.assertTrue(result["ok"])
            self.assertEqual(captured["task_id"], "20260101-x-1-a1")
            self.assertEqual(captured["runtime_agent"], "codex")
            self.assertTrue(captured["execute"])
            self.assertEqual(Path(captured["objective_file"]).read_text(encoding="utf-8"), "do it")

    def test_start_outside_orca_session_is_blocking(self):
        from agent_runtime.orca_delegate import DelegateError

        def refused(args):
            raise DelegateError("Orca did not start the worker (no_active_sender_terminal)",
                                code="no_active_sender_terminal")

        with tempfile.TemporaryDirectory() as tmp, patch("agent_runtime.orca_delegate.start", refused):
            result = OrcaExecutor(Path(tmp)).start({"id": "20260101-x-1", "project": "p", "role": "r"},
                                                   "o", 1, "claude", None)
        self.assertTrue(result["blocked"])
        self.assertEqual(result["code"], "no_active_sender_terminal")

    @unittest.skipUnless(os.name == "posix", "POSIX permissions")
    def test_private_directories_are_private_at_every_level(self):
        with tempfile.TemporaryDirectory() as tmp, patch("agent_runtime.orca_delegate.start",
                                                         lambda args: {"dispatch_id": "ctx_1"}):
            ops = Path(tmp) / "ops"
            ops.mkdir(mode=0o700)
            OrcaExecutor(ops).start({"id": "20260101-x-1", "project": "p", "role": "r"}, "o", 1, "claude", None)
            Memory(ops).add("agent", "sample", "note")
            for path in (ops / "tasks", ops / "tasks" / "20260101-x-1", ops / "memory", ops / "memory" / "agent"):
                self.assertEqual(path.stat().st_mode & 0o777, 0o700, path.name)
            self.assertEqual((ops / "tasks" / "20260101-x-1" / "objective-a1.txt").stat().st_mode & 0o777, 0o600)

    def test_unknown_start_is_flagged(self):
        from agent_runtime.orca_delegate import DelegateError

        def boom(args):
            raise DelegateError("worker start result is unknown; check")

        with tempfile.TemporaryDirectory() as tmp, patch("agent_runtime.orca_delegate.start", boom):
            result = OrcaExecutor(Path(tmp)).start({"id": "20260101-x-1", "project": "p", "role": "r"},
                                                   "o", 1, "claude", None)
        self.assertTrue(result["unknown"])


if __name__ == "__main__":
    unittest.main()


try:  # discover -s tests puts tests/ on sys.path; `-m unittest tests.test_ops` does not
    from test_orca_delegate import DelegateTestBase, settled_record  # noqa: E402
except ImportError:
    from tests.test_orca_delegate import DelegateTestBase, settled_record  # noqa: E402


class OrcaExecutorFakeOrcaTests(DelegateTestBase):
    """Scheduler → real delegate start/status/finish code → fake Orca executable.

    Still not a real Orca run: it proves the allow-listed argv and record handling only.
    """

    def test_queue_to_finish_through_delegate_commands(self):
        ops_dir = self.root / "ops"
        store = Store(ops_dir)
        self.addCleanup(store.close)
        queue = TaskQueue(store)
        config = parse_config({"schema_version": "1.0", "limits": {"backoff_seconds": [0]},
                               "projects": {"sample-project": {"orca_repo_id": "sample-repo"}}}, load_registry())
        scheduler = Scheduler(store, queue, config, OrcaExecutor(ops_dir, str(self.orca)), Memory(ops_dir))
        task = queue.create(title="t", objective="Inspect synthetic fixtures", agent_id="implementer",
                            role="implementer", project="sample-project", runtime="codex", execution="orca")
        self.answer("orchestration-worker-start", {"ok": True, "result": {"dispatchId": "ctx_sample01", "taskId": "task_sample01",
                                                    "runId": "run_sample01", "state": "ready"}})
        self.respond({**settled_record(), "dispatch": {"id": "ctx_sample01", "taskId": "task_sample01",
                                                       "status": "running"},
                      "projection": {"stage": {"detail": "running"}, "liveness": {"verdict": "alive"}}})
        summary = scheduler.tick()
        self.assertEqual(summary["started"], [task["id"]])
        running = queue.get(task["id"])
        self.assertEqual((running["status"], running["dispatch_id"]), ("running", "ctx_sample01"))
        argv = self.calls("orchestration-worker-start")[0]
        self.assertEqual(argv[argv.index("--repo") + 1], "id:sample-repo")
        self.assertEqual(argv[argv.index("--agent") + 1], "codex")
        self.assertEqual(scheduler.tick(reconcile=True)["settled"], [])  # still running
        self.respond(settled_record())
        self.assertEqual(scheduler.tick(reconcile=True)["settled"], [task["id"]])
        request = json.loads((self.root / "private" / "runs" / f"{task['id']}-a1" / "delegation-request.json")
                             .read_text(encoding="utf-8"))
        self.request = request
        done = scheduler.finish(task["id"], self.report())
        self.assertEqual(done["status"], "completed", done.get("failure_reason"))
        self.assertTrue(done["result"]["accepted"])
