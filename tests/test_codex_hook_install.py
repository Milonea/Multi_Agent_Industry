"""Synthetic tests for the user-level Codex hook installer; real Codex files are never used."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from agent_runtime import codex_hook_install
from agent_runtime.codex_hook_install import (
    HookInstallError, ROOT, STATUS_MESSAGE, apply_install, plan_install,
)

OTHER_GROUP = {"hooks": [{"type": "command", "command": "echo other", "timeout": 5}]}


@unittest.skipIf(os.name == "nt", "install-codex-hook supports macOS and Linux only")
class CodexHookInstallTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.codex_home = self.root / "codex"
        self.config_dir = self.root / "config"

    def plan(self, **kwargs):
        return plan_install(codex_home=self.codex_home, config_dir=self.config_dir, **kwargs)

    def hooks(self):
        return json.loads((self.codex_home / "hooks.json").read_text(encoding='utf-8'))

    def test_fresh_install_is_private_and_idempotent(self):
        result = apply_install(self.plan())
        self.assertEqual(result, {"changed": ["wrapper", "hooks.json"], "trust_review_required": True,
                                  "restart_required": False})
        wrapper = self.config_dir / "tools" / "global_route_hook.py"
        self.assertEqual(wrapper.stat().st_mode & 0o777, 0o600)
        self.assertEqual(wrapper.parent.stat().st_mode & 0o777, 0o700)
        self.assertIn(f"INSTALLED_ROOT = {json.dumps(str(ROOT))}", wrapper.read_text(encoding='utf-8'))
        groups = self.hooks()["hooks"]["UserPromptSubmit"]
        self.assertEqual(groups, [{"hooks": [{"type": "command", "command": f'python3 "{wrapper}"',
                                              "timeout": 10, "statusMessage": STATUS_MESSAGE}]}])
        again = self.plan()
        self.assertTrue(again.up_to_date)
        self.assertEqual(apply_install(again)["changed"], [])
        self.assertEqual(list(self.codex_home.glob("hooks.json.mai-backup-*")), [])

    def test_appends_after_existing_groups_and_backs_up(self):
        self.codex_home.mkdir()
        original = {"hooks": {"UserPromptSubmit": [OTHER_GROUP], "Stop": [OTHER_GROUP]}, "extra": True}
        (self.codex_home / "hooks.json").write_text(json.dumps(original), encoding='utf-8')
        (self.codex_home / "hooks.json").chmod(0o644)
        apply_install(self.plan())
        data = self.hooks()
        self.assertEqual(data["hooks"]["UserPromptSubmit"][0], OTHER_GROUP)
        self.assertEqual(len(data["hooks"]["UserPromptSubmit"]), 2)
        self.assertEqual(data["hooks"]["Stop"], [OTHER_GROUP])
        self.assertTrue(data["extra"])
        self.assertEqual((self.codex_home / "hooks.json").stat().st_mode & 0o777, 0o644)
        backups = list(self.codex_home.glob("hooks.json.mai-backup-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(json.loads(backups[0].read_text(encoding='utf-8')), original)

    def test_existing_registration_only_refreshes_wrapper(self):
        wrapper = self.config_dir / "tools" / "global_route_hook.py"
        wrapper.parent.mkdir(parents=True)
        wrapper.write_text("# stale copy\n", encoding='utf-8')
        self.codex_home.mkdir()
        # A differently quoted command that runs the same wrapper counts as registered.
        group = {"hooks": [{"type": "command", "command": f"python3 '{wrapper}'"}]}
        (self.codex_home / "hooks.json").write_text(json.dumps({"hooks": {"UserPromptSubmit": [group]}}), encoding='utf-8')
        plan = self.plan()
        self.assertTrue(plan.hook_registered)
        self.assertFalse(plan.wrapper_current)
        self.assertEqual(apply_install(plan), {"changed": ["wrapper"], "trust_review_required": False,
                                              "restart_required": False})
        self.assertEqual(self.hooks()["hooks"]["UserPromptSubmit"], [group])

    def test_refusals(self):
        self.codex_home.mkdir()
        hooks_path = self.codex_home / "hooks.json"
        for text in ("not json", "[]", '{"hooks": []}', '{"hooks": {"UserPromptSubmit": {}}}',
                     '{"hooks": {"UserPromptSubmit": [{"hooks": {}}]}}'):
            hooks_path.write_text(text, encoding='utf-8')
            with self.assertRaises(HookInstallError):
                self.plan()
        hooks_path.unlink()
        with self.assertRaises(HookInstallError):
            plan_install(codex_home=self.codex_home, config_dir=self.root / "un$afe")
        with self.assertRaises(HookInstallError):
            plan_install(codex_home=self.codex_home, config_dir=ROOT / "private-config")

    def run_wrapper(self, wrapper, cwd, extra_env=None):
        env = {k: v for k, v in os.environ.items() if k != "MULTI_AGENT_INDUSTRY_ROOT"}
        env.update({"MULTI_AGENT_INDUSTRY_PROJECT_OVERLAY": str(self.root / "missing-overlay.json"),
                    "MULTI_AGENT_INDUSTRY_PERSONA_SETTINGS": str(self.root / "missing-personas.json"),
                    "TMPDIR": str(self.root)})
        env.update(extra_env or {})
        event = {"hook_event_name": "UserPromptSubmit", "session_id": "synthetic-session-001",
                 "cwd": str(cwd), "prompt": "synthetic prompt"}
        return subprocess.run([sys.executable, str(wrapper)], input=json.dumps(event), capture_output=True,
                              text=True, env=env, timeout=30, check=False, encoding='utf-8')

    def test_installed_wrapper_behaviour(self):
        apply_install(self.plan())
        wrapper = self.config_dir / "tools" / "global_route_hook.py"
        outside = self.root / "elsewhere"
        outside.mkdir()
        inside = self.run_wrapper(wrapper, ROOT / "docs")
        self.assertEqual((inside.returncode, inside.stdout), (0, ""))
        delegated = self.run_wrapper(wrapper, outside)
        self.assertEqual(delegated.returncode, 0)
        self.assertIsInstance(json.loads(delegated.stdout), dict)
        missing = self.run_wrapper(wrapper, outside, {"MULTI_AGENT_INDUSTRY_ROOT": str(self.root / "gone")})
        self.assertEqual((missing.returncode, missing.stdout), (0, ""))

    def test_claude_install_appends_documented_fields_and_keeps_settings(self):
        claude = self.root / "claude"
        claude.mkdir()
        original = {"theme": "auto", "hooks": {"UserPromptSubmit": [OTHER_GROUP], "Stop": [OTHER_GROUP]}}
        (claude / "settings.json").write_text(json.dumps(original), encoding="utf-8")
        plan = plan_install(host="claude", claude_config_dir=claude, config_dir=self.config_dir)
        self.assertFalse(plan.hook_registered)
        result = apply_install(plan)
        self.assertEqual(result, {"changed": ["wrapper", "backup", "settings.json"], "trust_review_required": False,
                                  "restart_required": True})
        data = json.loads((claude / "settings.json").read_text(encoding="utf-8"))
        wrapper = self.config_dir / "tools" / "global_route_hook.py"
        self.assertEqual(data["theme"], "auto")
        self.assertEqual(data["hooks"]["Stop"], [OTHER_GROUP])
        self.assertEqual(data["hooks"]["UserPromptSubmit"], [OTHER_GROUP, {"hooks": [
            {"type": "command", "command": f'python3 "{wrapper}" --host claude', "timeout": 20,
             "onFailure": "block"}]}])
        self.assertEqual(len(list(claude.glob("settings.json.mai-backup-*"))), 1)
        again = plan_install(host="claude", claude_config_dir=claude, config_dir=self.config_dir)
        self.assertTrue(again.up_to_date)
        self.assertEqual(apply_install(again)["changed"], [])

    def test_codex_style_command_does_not_count_for_claude(self):
        claude = self.root / "claude"
        claude.mkdir()
        wrapper = self.config_dir / "tools" / "global_route_hook.py"
        group = {"hooks": [{"type": "command", "command": f'python3 "{wrapper}"'}]}
        (claude / "settings.json").write_text(json.dumps({"hooks": {"UserPromptSubmit": [group]}}), encoding="utf-8")
        self.assertFalse(plan_install(host="claude", claude_config_dir=claude, config_dir=self.config_dir).hook_registered)
        with self.assertRaises(HookInstallError):
            plan_install(host="gemini", config_dir=self.config_dir)

    def test_claude_wrapper_delegates_inside_the_checkout(self):
        apply_install(self.plan())
        wrapper = self.config_dir / "tools" / "global_route_hook.py"
        codex_inside = self.run_wrapper(wrapper, ROOT / "docs")
        self.assertEqual(codex_inside.stdout, "")
        env = {k: v for k, v in os.environ.items() if k != "MULTI_AGENT_INDUSTRY_ROOT"}
        env.update({"MULTI_AGENT_INDUSTRY_PROJECT_OVERLAY": str(self.root / "missing-overlay.json"),
                    "MULTI_AGENT_INDUSTRY_PERSONA_SETTINGS": str(self.root / "missing-personas.json"),
                    "TMPDIR": str(self.root)})
        event = {"hook_event_name": "UserPromptSubmit", "session_id": "synthetic-session-002", "cwd": str(ROOT / "docs"),
                 "transcript_path": str(self.root / "t.jsonl"), "permission_mode": "default", "prompt": "synthetic prompt"}
        claude_inside = subprocess.run([sys.executable, str(wrapper), "--host", "claude"], input=json.dumps(event),
                                       capture_output=True, text=True, encoding="utf-8", env=env, timeout=30, check=False)
        self.assertEqual(claude_inside.returncode, 0)
        self.assertEqual(json.loads(claude_inside.stdout)["hookSpecificOutput"]["hookEventName"], "UserPromptSubmit")
        for extra in (["--host", "claude", "--unexpected"], ["--host", "codex"], ["--host"]):
            odd = subprocess.run([sys.executable, str(wrapper), *extra], input=json.dumps(event), capture_output=True,
                                 text=True, encoding="utf-8", env=env, timeout=30, check=False)
            self.assertEqual(json.loads(odd.stdout)["decision"], "block", extra)

    def claude_settings(self, payload):
        claude = self.root / "claude"
        claude.mkdir(exist_ok=True)
        (claude / "settings.json").write_text(json.dumps(payload), encoding="utf-8")
        return claude

    def test_apply_merges_onto_changes_made_after_planning(self):
        claude = self.claude_settings({"theme": "auto", "hooks": {}})
        plan = plan_install(host="claude", claude_config_dir=claude, config_dir=self.config_dir)
        (claude / "settings.json").write_text(json.dumps({"theme": "concurrent", "new_key": 1, "hooks": {}}),
                                             encoding="utf-8")
        apply_install(plan)
        data = json.loads((claude / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual((data["theme"], data["new_key"]), ("concurrent", 1))
        self.assertEqual(len(data["hooks"]["UserPromptSubmit"]), 1)

    def test_change_during_apply_writes_nothing(self):
        claude = self.claude_settings({"theme": "auto", "hooks": {}})
        plan = plan_install(host="claude", claude_config_dir=claude, config_dir=self.config_dir)
        original = codex_hook_install._load_hooks

        def load_then_race(path, label="x"):
            data = original(path, label)
            path.write_text(json.dumps({"theme": "racing", "hooks": {}}), encoding="utf-8")
            return data

        with patch.object(codex_hook_install, "_load_hooks", side_effect=load_then_race):
            with self.assertRaisesRegex(HookInstallError, "changed during install"):
                apply_install(plan)
        self.assertEqual(json.loads((claude / "settings.json").read_text(encoding="utf-8")),
                         {"theme": "racing", "hooks": {}})

    def test_symlinked_settings_keep_the_link(self):
        target_dir = self.root / "dotfiles"
        target_dir.mkdir()
        target = target_dir / "settings.json"
        target.write_text(json.dumps({"hooks": {}}), encoding="utf-8")
        claude = self.root / "claude"
        claude.mkdir()
        (claude / "settings.json").symlink_to(target)
        apply_install(plan_install(host="claude", claude_config_dir=claude, config_dir=self.config_dir))
        self.assertTrue((claude / "settings.json").is_symlink())
        self.assertEqual(len(json.loads(target.read_text(encoding="utf-8"))["hooks"]["UserPromptSubmit"]), 1)
        self.assertEqual(len(list(target_dir.glob("settings.json.mai-backup-*"))), 1)

    def test_registration_requires_the_exact_command(self):
        wrapper = self.config_dir / "tools" / "global_route_hook.py"
        for command, expected in ((f'python3 "{wrapper}" --host claude --unexpected', False),
                                  (f"python3 '{wrapper}' --host claude", True),
                                  (f'python3 "{wrapper}.bak" --host claude', False)):
            entry = {"type": "command", "command": command, "timeout": 20, "onFailure": "block"}
            claude = self.claude_settings({"hooks": {"UserPromptSubmit": [{"hooks": [entry]}]}})
            with self.subTest(command=command):
                self.assertEqual(plan_install(host="claude", claude_config_dir=claude,
                                              config_dir=self.config_dir).hook_registered, expected)

    def test_outdated_claude_entry_is_upgraded_in_place(self):
        wrapper = self.config_dir / "tools" / "global_route_hook.py"
        old = {"hooks": [{"type": "command", "command": f'python3 "{wrapper}" --host claude', "timeout": 10}]}
        claude = self.claude_settings({"hooks": {"UserPromptSubmit": [OTHER_GROUP, old]}})
        plan = plan_install(host="claude", claude_config_dir=claude, config_dir=self.config_dir)
        self.assertFalse(plan.hook_registered)  # a fail-open entry is not current
        result = apply_install(plan)
        self.assertIn("upgraded", result["changed"])
        groups = json.loads((claude / "settings.json").read_text(encoding="utf-8"))["hooks"]["UserPromptSubmit"]
        self.assertEqual(len(groups), 2)
        self.assertEqual(groups[0], OTHER_GROUP)
        self.assertEqual(groups[1]["hooks"][0], {"type": "command", "command": f'python3 "{wrapper}" --host claude',
                                                 "timeout": 20, "onFailure": "block"})
        self.assertTrue(plan_install(host="claude", claude_config_dir=claude, config_dir=self.config_dir).up_to_date)

    def test_hook_removed_after_planning_is_restored(self):
        claude = self.claude_settings({"hooks": {}})
        apply_install(plan_install(host="claude", claude_config_dir=claude, config_dir=self.config_dir))
        plan = plan_install(host="claude", claude_config_dir=claude, config_dir=self.config_dir)
        self.assertTrue(plan.hook_registered)
        (claude / "settings.json").write_text(json.dumps({"theme": "other", "hooks": {}}), encoding="utf-8")
        apply_install(plan)
        data = json.loads((claude / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(data["theme"], "other")
        self.assertEqual(len(data["hooks"]["UserPromptSubmit"]), 1)

    def test_write_after_replace_is_detected(self):
        claude = self.claude_settings({"hooks": {}})
        plan = plan_install(host="claude", claude_config_dir=claude, config_dir=self.config_dir)
        original = codex_hook_install._atomic_write

        def write_then_race(path, text, mode):
            original(path, text, mode)
            if path.name == "settings.json":
                path.write_text(json.dumps({"theme": "late", "hooks": {}}), encoding="utf-8")

        with patch.object(codex_hook_install, "_atomic_write", side_effect=write_then_race):
            with self.assertRaisesRegex(HookInstallError, "changed by another program"):
                apply_install(plan)

    def test_cli_check_reports_status(self):
        command = [sys.executable, "-m", "agent_runtime", "install-codex-hook", "--codex-home", str(self.codex_home), "--check"]
        env = dict(os.environ, HOME=str(self.root), XDG_CONFIG_HOME=str(self.config_dir))
        result = subprocess.run(command, capture_output=True, text=True, cwd=ROOT, env=env, check=False, encoding='utf-8')
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout), {"wrapper_current": False, "hook_registered": False})
        self.assertFalse((self.codex_home / "hooks.json").exists())


@unittest.skipUnless(os.name == "nt", "Windows refusal path")
class CodexHookInstallWindowsTests(unittest.TestCase):
    def test_windows_is_refused_without_writing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with self.assertRaisesRegex(HookInstallError, "macOS and Linux only"):
                plan_install(codex_home=root / "codex", config_dir=root / "config")
            self.assertEqual(list(root.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
