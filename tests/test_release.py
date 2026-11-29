"""Version and release-notes checks; synthetic changelog text only."""
from pathlib import Path
import re
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

from agent_runtime import __version__  # noqa: E402
from release_notes import FOOTER, ReleaseError, changelog_section, release_notes, released_versions  # noqa: E402

SAMPLE = """# 변경 기록

## 미출시

- 다음 변경

## 1.2.0 — 2026-01-02

- 새 기능

## 1.1.0 — 2026-01-01

### 하위

- 이전 기능
"""


class ReleaseNotesTests(unittest.TestCase):
    def test_version_is_semver_and_matches_changelog(self):
        self.assertRegex(__version__, r"^\d+\.\d+\.\d+$")
        changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
        self.assertEqual(released_versions(changelog)[0], __version__)

    def test_sections(self):
        self.assertEqual(released_versions(SAMPLE), ["1.2.0", "1.1.0"])
        self.assertEqual(changelog_section(SAMPLE, "1.2.0"), "- 새 기능\n")
        self.assertEqual(changelog_section(SAMPLE, "1.1.0"), "### 하위\n\n- 이전 기능\n")
        for missing in ("1.0.0", "1.2"):
            with self.assertRaises(ReleaseError):
                changelog_section(SAMPLE, missing)
        with self.assertRaises(ReleaseError):
            changelog_section("## 2.0.0 — 2026-02-02\n\n## 1.0.0\n- x\n", "2.0.0")

    def test_tag_must_match_version(self):
        self.assertEqual(release_notes("v1.2.0", SAMPLE, version="1.2.0"), "- 새 기능\n" + FOOTER)
        for tag in ("1.2.0", "v1.2", "v1.2.0-rc1", "v1.2.0\n", "v1.1.0"):
            with self.subTest(tag=tag), self.assertRaises(ReleaseError):
                release_notes(tag, SAMPLE, version="1.2.0")

    def test_cli(self):
        script = ROOT / "scripts" / "release_notes.py"
        good = subprocess.run([sys.executable, str(script), "--tag", f"v{__version__}"],
                              capture_output=True, text=True, encoding="utf-8", check=False)
        self.assertEqual(good.returncode, 0, good.stderr)
        self.assertTrue(good.stdout.endswith(FOOTER))
        bad = subprocess.run([sys.executable, str(script), "--tag", "v999.0.0"],
                             capture_output=True, text=True, encoding="utf-8", check=False)
        self.assertEqual(bad.returncode, 1)
        self.assertIn("Release refused", bad.stderr)

    def test_cli_version_flag(self):
        result = subprocess.run([sys.executable, "-m", "agent_runtime", "--version"], cwd=ROOT,
                                capture_output=True, text=True, encoding="utf-8", check=False)
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), f"python -m agent_runtime {__version__}")

    def test_release_workflow_is_tag_only_and_pinned(self):
        workflow = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
        self.assertIn('tags: ["v*.*.*"]', workflow)
        self.assertNotIn("pull_request", workflow)
        for uses in re.findall(r"uses:\s*(\S+)", workflow):
            self.assertRegex(uses, r"@[0-9a-f]{40}$")


if __name__ == "__main__":
    unittest.main()
