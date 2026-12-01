"""Scan tracked (or staged) files for personal data before a public commit.

Generic patterns run everywhere (CI included). Personal names, project ids and other
private terms go in a private denylist outside the repository, one term per line:
``<user config dir>/private-denylist.txt`` or ``MULTI_AGENT_INDUSTRY_DENYLIST``.

    python scripts/check_private_leaks.py            # all tracked files
    python scripts/check_private_leaks.py --staged   # only staged changes (pre-commit)
"""

from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

PATTERNS = {
    "macos-home-path": re.compile(r"/Users/(?!<|\.\.\.|__|example|name|you)[A-Za-z0-9._-]+/"),
    "github-token": re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}"),
    "openai-or-anthropic-key": re.compile(r"sk-(?:ant-)?[A-Za-z0-9_-]{24,}"),
    "aws-key": re.compile(r"AKIA[0-9A-Z]{16}"),
    "private-key": re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"),
    "notion-token": re.compile(r"(?:secret|ntn)_[A-Za-z0-9]{40,}"),
}
SKIP = {"scripts/check_private_leaks.py"}


def _denylist() -> list[str]:
    from agent_runtime.private_files import user_config_directory
    path = Path(os.environ.get("MULTI_AGENT_INDUSTRY_DENYLIST") or user_config_directory() / "private-denylist.txt")
    if not path.is_file():
        return []
    return [line.strip() for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.startswith("#")]


def term_matches(term: str, text: str) -> bool:
    """ASCII terms match whole words (``Lumi`` must not hit ``illuminate``); others match substrings."""

    if term.isascii():
        return re.search(r"(?<![A-Za-z0-9])" + re.escape(term) + r"(?![A-Za-z0-9])", text, re.IGNORECASE) is not None
    return term.lower() in text.lower()


def _files(staged: bool) -> list[str]:
    command = ["git", "diff", "--cached", "--name-only", "--diff-filter=ACMR"] if staged else ["git", "ls-files"]
    return [f for f in subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=True).stdout.splitlines()
            if f and f not in SKIP]


def _content(name: str, staged: bool) -> str:
    if staged:
        return subprocess.run(["git", "show", f":{name}"], cwd=ROOT, capture_output=True, check=False).stdout \
            .decode("utf-8", "replace")
    try:
        return (ROOT / name).read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        return ""


def main(argv: list[str]) -> int:
    staged = "--staged" in argv
    terms = _denylist()
    findings = []
    for name in _files(staged):
        text = _content(name, staged)
        for label, pattern in PATTERNS.items():
            if pattern.search(text):
                findings.append((name, label))
        for index, term in enumerate(terms):
            if term_matches(term, text):
                findings.append((name, f"denylist #{index + 1}"))  # never print the private term
    for name, label in findings:
        print(f"개인 데이터 의심: {name} ({label})", file=sys.stderr)
    print({"status": "FAIL" if findings else "PASS", "files": len(_files(staged)), "denylist_terms": len(terms)})
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
