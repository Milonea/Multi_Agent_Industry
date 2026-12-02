from __future__ import annotations

import json
from pathlib import Path
import unittest

from portfolio_control_plane import (
    ContractError,
    EvidenceReport,
    ValidationPolicyRegistry,
    default_capability_registry,
    default_validation_policy_registry,
    execute_plan,
    make_run_result,
    approve_plan,
    build_cross_domain_plan,
)


ROOT = Path(__file__).resolve().parents[1]


def run_envelope() -> dict:
    return make_run_result(
        run={
            "id": "run-sample-001",
            "project": "example-owner/example-project",
            "capability": "task.contract.validate",
            "request_summary": "validate the local contract",
            "base_sha": "a" * 40,
            "head_sha": "b" * 40,
        },
        result={
            "status": "PASS",
            "summary": "contract validated",
            "changed_paths": [],
            "external_writes": {"attempted": False, "count": 0, "targets": []},
            "tests": [{"name": "contract", "status": "PASS"}],
            "risks": [],
            "rollback": "revert the scoped commit",
        },
        validation={"validator": "validator", "cycle": 0, "findings": [], "next_action": "review"},
    )


class PortfolioContractTests(unittest.TestCase):
    def test_run_result_is_validated_and_strict(self) -> None:
        envelope = run_envelope()
        self.assertEqual(envelope["result"]["status"], "PASS")
        envelope["result"]["external_writes"] = {"attempted": False, "count": 1, "targets": []}
        with self.assertRaises(ContractError):
            run_envelope_from(envelope)

    def test_default_capability_registry_is_generic_and_read_only(self) -> None:
        capabilities = default_capability_registry()
        self.assertTrue(
            capabilities.resolve(
                "task.contract.validate", action="validate", requested_tools=("read:contracts",)
            ).allowed
        )
        self.assertFalse(
            capabilities.resolve(
                "task.contract.validate", action="write", requested_tools=("write:repository",)
            ).allowed
        )
        self.assertFalse(capabilities.resolve("unknown.external.write", action="write").allowed)
        policies = default_validation_policy_registry()
        self.assertEqual(policies.get("framework", "core").max_cycles, 3)

    def test_workflow_plan_requires_approval_and_never_calls_an_adapter(self) -> None:
        plan = build_cross_domain_plan(
            run_id="plan-sample-001",
            stages=[
                {
                    "name": "validate-contract",
                    "capability": "task.contract.validate",
                    "action": "validate",
                    "status": "verified",
                    "tools": ["read:contracts"],
                    "provenance": ["fixture://contract"],
                }
            ],
        )
        self.assertEqual(plan["status"], "approval_required")
        self.assertEqual(plan["risk"]["external_writes"], [])
        self.assertEqual(execute_plan(plan)["status"], "HOLD_MANUAL")
        approved = approve_plan(plan, approved_by="reviewer", scope="one local test run")
        execution = execute_plan(approved)
        self.assertEqual(execution["status"], "NEEDS_MANUAL")
        self.assertFalse(execution["executed"])
        self.assertEqual(execution["external_writes"], [])

    def test_unknown_capability_blocks_plan(self) -> None:
        plan = build_cross_domain_plan(
            stages=[{"name": "unknown", "capability": "unregistered.write", "action": "write"}]
        )
        self.assertEqual(plan["status"], "HOLD_MANUAL")
        self.assertTrue(plan["risk"]["manual_gates"])

    def test_evidence_report_redacts_url_parameters_and_free_text_secrets(self) -> None:
        report = EvidenceReport.from_envelope(run_envelope(), agent="agent Bearer synthetic-placeholder")
        self.assertNotIn("synthetic-placeholder", json.dumps(report.to_dict()))
        self.assertNotIn("raw_conversation", json.dumps(report.to_dict()))
        self.assertIn("Run run-sample-001", report.render("custom.integration"))
        with self.assertRaises(ValueError):
            report.render("Custom Integration")

    def test_evidence_report_masks_shared_tokens_and_personal_paths(self) -> None:
        envelope = run_envelope()
        values = ("sk-" + "Synthetic0123456789" * 2, "ghp_syntheticOnly123",
                  "/Users/example-person/private.txt", "/home/example-person/private.txt",
                  r"C:\Users\example-person\private.txt")
        envelope["result"]["rollback"] = " | ".join(values)
        report = EvidenceReport.from_envelope(envelope, agent="synthetic-agent")
        self.assertEqual(report.rollback, " | ".join(["[REDACTED]"] * len(values)))
        for value in values:
            self.assertNotIn(value, json.dumps(report.to_dict()))

    def test_evidence_report_preserves_ids_relative_paths_and_urls(self) -> None:
        envelope = run_envelope()
        values = ("SK-42", "docs/sk-guide.md", "https://example.org/home/guide",
                  "orca:dispatch:ctx_sample01",
                  "docs/home/guide", "https://example.org/Users/guide",
                  "SK-" + "Synthetic0123456789" * 2,
                  "prefixsk-" + "Synthetic0123456789" * 2)
        envelope["result"]["rollback"] = " | ".join(values)
        report = EvidenceReport.from_envelope(envelope, agent="synthetic-agent")
        self.assertEqual(report.rollback, envelope["result"]["rollback"])

    def test_evidence_report_masks_quoted_paths_with_spaces_and_forged_dispatch_tokens(self) -> None:
        envelope = run_envelope()
        private = ("/Users/example-person/My Projects/a.txt", "/home/example-person/My Dir/b c.txt",
                   r"C:\Users\example-person\My Docs\c.txt", "/Users/example-person/Single Quoted/d.txt")
        forged = "orca:dispatch:sk-" + "Forged0123456789" * 2
        public = ("SK-42", "docs/sk-guide.md", "https://example.org/home/guide", "orca:dispatch:ctx_sample01")
        envelope["result"]["rollback"] = (
            f'open "{private[0]}" then "{private[1]}" and "{private[2]}" or \'{private[3]}\' '
            f"| {forged} | " + " | ".join(public)
        )
        report = EvidenceReport.from_envelope(envelope, agent="synthetic-agent")
        dumped = json.dumps(report.to_dict())
        for value in private + (forged, "Forged0123456789", "example-person", "My Projects", "Single Quoted"):
            self.assertNotIn(value, dumped)
            self.assertNotIn(value, report.rollback)
        self.assertIn("orca:dispatch:[REDACTED]", report.rollback)
        self.assertEqual(report.rollback.count("[REDACTED]"), len(private) + 1)
        for value in public:
            self.assertIn(value, report.rollback)

    def test_receipt_verified_dispatch_reference_survives_shared_masking(self) -> None:
        import argparse
        import os
        import tempfile
        from unittest.mock import patch

        from adapters.orca.result import map_result
        from agent_runtime.orca_dispatch import load_registry, plan

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            overlay = root / "overlay.json"
            overlay.write_text(json.dumps({"schema_version": "1.0", "scope": "personal", "projects": {"sample-project": {
                "owner_agent_id": "implementer", "status": "active", "constraints": ["Synthetic scope only"],
                "validation": [["python3", "-V"]],
                "runtime": {"provider": "orca", "agent": "codex", "workspace": "new-top-level"}}}}), encoding="utf-8")
            overlay.chmod(0o600)
            objective = root / "objective.txt"
            objective.write_text("Inspect synthetic fixtures", encoding="utf-8")
            with patch.dict(os.environ, {"MULTI_AGENT_INDUSTRY_PROJECT_OVERLAY": str(overlay),
                                         "MULTI_AGENT_INDUSTRY_PERSONA_SETTINGS": str(root / "absent.json")}):
                request = plan(argparse.Namespace(
                    project="sample-project", role="implementer", agent=None, runtime_agent=None,
                    objective_file=str(objective), task_id="20261128-sample-task", output_dir=None,
                    orca_repo_id=None))["request"]
                dispatch_id = "sk-" + "Dispatch0123456789" * 2
                forged = "orca:dispatch:sk-" + "Forged0123456789" * 2
                report = {k: request[k] for k in ("contract_version", "task_id", "route_id", "agent_id",
                                                  "runtime_agent", "project_root", "scope")}
                report.update(status="completed", summary="see " + forged, changed_files=[],
                              commands_run=["python3 -V"],
                              validation={"passed": ["python3 -V"], "failed": [], "not_run": []},
                              risks_or_side_effects=[], remaining_work=[],
                              evidence=['ran "/Users/example-person/My Projects/a.txt" ' + forged
                                        + " SK-42 docs/sk-guide.md https://example.org/home/guide"])
                receipt = {"taskId": "sample-task", "dispatchId": dispatch_id, "outcome": "succeeded",
                           "runtime_executed": True}
                result = map_result(request, receipt, load_registry(), report)["result"]
        self.assertEqual(result["evidence"][-1], "orca:dispatch:" + dispatch_id)
        self.assertEqual(result["summary"], "see orca:dispatch:[REDACTED]")
        self.assertEqual(result["evidence"][0], 'ran "[REDACTED]" orca:dispatch:[REDACTED] SK-42 '
                         "docs/sk-guide.md https://example.org/home/guide")

    def test_all_schema_files_are_valid_json(self) -> None:
        schemas = list((ROOT / ".agents").rglob("*.schema.json"))
        schemas += list((ROOT / "agents").rglob("*.schema.json"))
        schemas += list((ROOT / "portfolio_control_plane").rglob("*.schema.json"))
        self.assertGreaterEqual(len(schemas), 12)
        for path in schemas:
            with self.subTest(path=path.relative_to(ROOT)):
                schema = json.loads(path.read_text(encoding="utf-8"))
                self.assertIn("$schema", schema)
                self.assertIn("$id", schema)


def run_envelope_from(envelope: dict) -> dict:
    from portfolio_control_plane.contracts import validate_run_result

    return validate_run_result(envelope)


if __name__ == "__main__":
    unittest.main()
