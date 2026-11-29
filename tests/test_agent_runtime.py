from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import unittest

from agent_runtime.handoff import accept_handoff_result
from agent_runtime.persona import presentation_context
from agent_runtime.registry import AgentRegistry, RegistryValidationError
from agent_runtime.routing import ConversationState, resolve_route


ROOT = Path(__file__).resolve().parents[1]


def load_registry_data() -> dict:
    return json.loads((ROOT / ".agents" / "registry.json").read_text(encoding="utf-8"))


class AgentRuntimeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.raw = load_registry_data()
        self.registry = AgentRegistry.from_dict(self.raw)

    def test_registry_loads_without_registered_projects(self) -> None:
        self.assertEqual(len(self.registry.agents), 10)
        self.assertEqual(self.registry.project_routes, {})
        self.assertEqual(self.registry.max_registered_agents, 100)
        self.assertEqual(self.registry.max_concurrent_agents, 4)

    def test_direct_agent_role_and_continuity_routes(self) -> None:
        direct = resolve_route(self.registry, explicit_agent_id="reviewer")
        self.assertTrue(direct.allowed)
        self.assertEqual(direct.route_source, "explicit_agent")
        self.assertEqual(direct.state.active_agent_id, "reviewer")

        role = resolve_route(self.registry, requested_role="validator")
        self.assertEqual(role.state.active_agent_id, "validator")
        self.assertEqual(role.route_source, "role")

        continuation = resolve_route(self.registry, previous=direct.state)
        self.assertEqual(continuation.state.active_agent_id, "reviewer")
        self.assertEqual(continuation.route_source, "continuity")

    def test_project_switch_and_project_routes(self) -> None:
        configured = copy.deepcopy(self.raw)
        configured["project_routes"] = {"sample-project": "implementer"}
        registry = AgentRegistry.from_dict(configured)
        decision = resolve_route(registry, project_id="sample-project")
        self.assertEqual(decision.state.active_agent_id, "implementer")
        self.assertEqual(decision.state.active_project_id, "sample-project")
        self.assertEqual(decision.route_source, "project")
        self.assertEqual(
            resolve_route(registry, project_id="unregistered-project").status,
            "blocked",
        )

    def test_project_route_objects_with_paths_are_backward_compatible(self) -> None:
        configured = copy.deepcopy(self.raw)
        configured["project_routes"] = {
            "sample-alpha": {"agent_id": "implementer", "path": "examples/sample-alpha"},
            "sample-beta": {"agent_id": "reviewer"},
            "sample-gamma": "validator",
        }
        registry = AgentRegistry.from_dict(configured)
        self.assertEqual(
            registry.project_routes,
            {"sample-alpha": "implementer", "sample-beta": "reviewer", "sample-gamma": "validator"},
        )
        self.assertEqual(registry.project_paths, {"sample-alpha": "examples/sample-alpha"})
        base = Path(os.path.abspath("/synthetic/framework"))  # drive-qualified on Windows
        self.assertEqual(
            registry.project_for_working_directory(base / "examples/sample-alpha/src", base_dir=base),
            "sample-alpha",
        )
        self.assertIsNone(
            registry.project_for_working_directory(base / "examples/sample-alpha-other", base_dir=base)
        )
        with self.assertRaises(RegistryValidationError):
            registry.project_for_working_directory(Path("relative"), base_dir=base)

    def test_invalid_project_paths_fail_closed(self) -> None:
        for route in (
            {"agent_id": "implementer", "path": ""},
            {"agent_id": "implementer", "path": "~/synthetic"},
            {"agent_id": "implementer", "path": "examples/../outside"},
            {"agent_id": "implementer", "path": " padded"},
            {"agent_id": "implementer", "path": 7},
            {"agent_id": "implementer", "path": "examples/a", "permissions": ["deploy"]},
            {"path": "examples/a"},
            {"agent_id": "unknown-agent", "path": "examples/a"},
        ):
            configured = copy.deepcopy(self.raw)
            configured["project_routes"] = {"sample-project": route}
            with self.subTest(route=route), self.assertRaises(RegistryValidationError):
                AgentRegistry.from_dict(configured)
        configured = copy.deepcopy(self.raw)
        configured["project_routes"] = {
            "sample-alpha": {"agent_id": "implementer", "path": "examples/same"},
            "sample-beta": {"agent_id": "reviewer", "path": "examples/same/"},
        }
        with self.assertRaises(RegistryValidationError):
            AgentRegistry.from_dict(configured)

    def test_ambiguous_resolved_project_paths_fail_closed(self) -> None:
        configured = copy.deepcopy(self.raw)
        configured["project_routes"] = {
            "sample-alpha": {"agent_id": "implementer", "path": "/synthetic/framework/examples/same"},
            "sample-beta": {"agent_id": "reviewer", "path": "examples/same"},
        }
        registry = AgentRegistry.from_dict(configured)
        base = Path("/synthetic/framework")
        with self.assertRaises(RegistryValidationError):
            registry.project_for_working_directory(base / "examples/same", base_dir=base)

    def test_route_precedence_with_working_directory_project(self) -> None:
        configured = copy.deepcopy(self.raw)
        configured["project_routes"] = {
            "sample-alpha": {"agent_id": "implementer", "path": "examples/sample-alpha"},
            "sample-gamma": "validator",
        }
        registry = AgentRegistry.from_dict(configured)

        cwd_only = resolve_route(registry, working_directory_project_id="sample-alpha")
        self.assertEqual(cwd_only.route_source, "working_directory")
        self.assertEqual(cwd_only.state.active_agent_id, "implementer")
        self.assertEqual(cwd_only.state.active_project_id, "sample-alpha")

        explicit_project = resolve_route(
            registry, project_id="sample-gamma", working_directory_project_id="sample-alpha"
        )
        self.assertEqual(explicit_project.route_source, "project")
        self.assertEqual(explicit_project.state.active_project_id, "sample-gamma")

        explicit_agent = resolve_route(
            registry, explicit_agent_id="reviewer", working_directory_project_id="sample-alpha"
        )
        self.assertEqual(explicit_agent.state.active_agent_id, "reviewer")
        self.assertEqual(explicit_agent.state.active_project_id, "sample-alpha")

        continued = resolve_route(
            registry, previous=explicit_project.state, working_directory_project_id="sample-alpha"
        )
        self.assertEqual(continued.route_source, "continuity")
        self.assertEqual(continued.state.active_project_id, "sample-gamma")

        unregistered = resolve_route(registry, working_directory_project_id="sample-missing")
        self.assertEqual(unregistered.status, "blocked")

        configured["agents"][2]["runtime_binding"]["enabled"] = False
        disabled = AgentRegistry.from_dict(configured)
        self.assertEqual(
            resolve_route(disabled, working_directory_project_id="sample-alpha").status, "blocked"
        )

    def test_last_step_falls_back_to_registry_default_agent(self) -> None:
        fallback = resolve_route(self.registry)
        self.assertTrue(fallback.allowed)
        self.assertEqual(fallback.route_source, "coordinator")
        self.assertEqual(fallback.state.active_agent_id, self.registry.default_agent_id)
        self.assertIsNone(fallback.state.active_project_id)

    def test_unregistered_or_disabled_agent_fails_closed(self) -> None:
        self.assertEqual(
            resolve_route(self.registry, explicit_agent_id="unknown-agent").status,
            "blocked",
        )
        configured = copy.deepcopy(self.raw)
        configured["agents"][1]["runtime_binding"]["enabled"] = False
        registry = AgentRegistry.from_dict(configured)
        self.assertEqual(resolve_route(registry, explicit_agent_id="architect").status, "blocked")

    def test_multiple_instances_of_one_role_are_supported_but_not_ambiguous(self) -> None:
        configured = copy.deepcopy(self.raw)
        extra = copy.deepcopy(configured["agents"][2])
        extra["agent_id"] = "implementer_secondary"
        extra["runtime_binding"]["agent_name"] = "implementer_secondary"
        configured["agents"].append(extra)
        registry = AgentRegistry.from_dict(configured)
        self.assertEqual(len(registry.for_role("implementer")), 2)
        self.assertEqual(resolve_route(registry, requested_role="implementer").status, "blocked")
        self.assertEqual(
            resolve_route(registry, explicit_agent_id="implementer_secondary").state.active_agent_id,
            "implementer_secondary",
        )

    def test_presentation_profile_cannot_grant_permissions_or_change_role(self) -> None:
        agent = self.registry.get("implementer")
        original_permissions = agent.permissions
        context = presentation_context(
            agent,
            {
                "profile_id": "neutral-example",
                "locale": "ko-KR",
                "style": "짧고 근거 중심으로 설명한다",
                "tone_tags": ["clear"],
            },
        )
        self.assertIn("presentation preference only", context)
        self.assertEqual(agent.role, "implementer")
        self.assertEqual(agent.permissions, original_permissions)
        self.assertNotIn("write_external", agent.permissions)

        with self.assertRaises(RegistryValidationError):
            presentation_context(
                agent,
                {
                    "profile_id": "unsafe-style",
                    "locale": "en-US",
                    "style": "style",
                    "tone_tags": [],
                    "permissions": ["write_external"],
                },
            )

    def test_personal_identity_context_uses_identity_but_hides_provenance(self) -> None:
        agent = self.registry.get("reviewer")
        original_permissions = agent.permissions
        context = presentation_context(
            agent,
            {
                "profile_id": "private_character",
                "locale": "ko-KR",
                "style": "차분하고 근거 중심으로 답한다",
                "tone_tags": ["careful"],
                "identity_data": {
                    "canonical_record": {
                        "conversation_name": "Example",
                        "teacher_address": "선생님",
                        "speech_style": {"tone": "간결한 존댓말"},
                    },
                    "related_records": [
                        {"source": "private/relationship-path.yaml", "record": {"pair": "example"}}
                    ],
                },
                "source": {
                    "project": "private-source-name",
                    "records": [
                        {
                            "path": "personas/example.yaml",
                            "record_id": "example",
                            "sha256": "a" * 64,
                        }
                    ],
                },
            },
        )
        self.assertIn('"conversation_name":"Example"', context)
        self.assertIn("presentation reference only", context)
        self.assertIn("permissions", context)
        self.assertNotIn("private-source-name", context)
        self.assertNotIn("personas/example.yaml", context)
        self.assertNotIn("private/relationship-path.yaml", context)
        self.assertEqual(agent.role, "reviewer")
        self.assertEqual(agent.permissions, original_permissions)

    def test_handoff_requires_real_execution_and_evidence(self) -> None:
        no_run = accept_handoff_result(
            self.registry,
            {
                "agent_id": "implementer",
                "status": "completed",
                "runtime_executed": False,
                "summary": "not actually run",
                "evidence": [],
            },
        )
        self.assertEqual(no_run.status, "blocked")
        self.assertIsNone(no_run.reported_agent_id)
        self.assertEqual(no_run.speaker_owner_id, "coordinator")

        no_evidence = accept_handoff_result(
            self.registry,
            {
                "agent_id": "implementer",
                "status": "completed",
                "runtime_executed": True,
                "summary": "claimed completion",
                "evidence": [],
            },
        )
        self.assertEqual(no_evidence.status, "blocked")
        self.assertIsNone(no_evidence.reported_agent_id)

        accepted = accept_handoff_result(
            self.registry,
            {
                "agent_id": "implementer",
                "status": "completed",
                "runtime_executed": True,
                "summary": "validated change",
                "evidence": ["tests/test_agent_runtime.py::test_handoff"],
            },
        )
        self.assertEqual(accepted.status, "completed")
        self.assertEqual(accepted.reported_agent_id, "implementer")
        self.assertEqual(accepted.speaker_owner_id, "coordinator")

    def test_state_round_trip_is_strict_and_minimal(self) -> None:
        state = ConversationState(
            active_agent_id="reviewer",
            active_project_id="sample-project",
            supporting_agent_ids=("researcher",),
        )
        self.assertEqual(ConversationState.from_dict(state.to_dict()), state)
        with self.assertRaises(ValueError):
            ConversationState.from_dict({**state.to_dict(), "prompt": "must not persist"})

    def test_registry_rejects_permission_or_limit_escalation(self) -> None:
        configured = copy.deepcopy(self.raw)
        configured["limits"]["external_write_approval_required"] = False
        with self.assertRaises(RegistryValidationError):
            AgentRegistry.from_dict(configured)

    def test_release_incident_and_fallback_roles_are_bounded(self) -> None:
        self.assertEqual(self.registry.get("release_manager").permissions, ("read_workspace",))
        self.assertEqual(self.registry.get("incident_commander").permissions, ("read_workspace",))
        self.assertEqual(self.registry.get("fallback_investigator").permissions, ("read_workspace",))
        self.assertTrue(resolve_route(self.registry, requested_role="release_manager").allowed)
        self.assertTrue(resolve_route(self.registry, requested_role="incident_commander").allowed)
        configured = copy.deepcopy(self.raw)
        configured["limits"]["max_concurrent_agents"] = 101
        with self.assertRaises(RegistryValidationError):
            AgentRegistry.from_dict(configured)


if __name__ == "__main__":
    unittest.main()
