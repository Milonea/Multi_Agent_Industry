"""Check a release tag against the package version and extract its CHANGELOG section.

Usage:
    python scripts/release_notes.py --tag v0.2.0 [--output notes.md]

Refuses unless the tag is vMAJOR.MINOR.PATCH, equals v{agent_runtime.__version__},
and CHANGELOG.md has a non-empty "## MAJOR.MINOR.PATCH" section. Writes the section
body (without its heading) plus a fixed verification-scope footer.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from agent_runtime import __version__  # noqa: E402

TAG_RE = re.compile(r"v(\d+\.\d+\.\d+)")
HEADING_RE = re.compile(r"^## (\d+\.\d+\.\d+)(?:\s|$)")
FOOTER = (
    "\n---\n\n"
    "검증 범위와 미검증 항목은 저장소의 `.codex/PROJECT_PROFILE.md`와 "
    "`docs/migration-report.md`를 참고하세요.\n"
)


class ReleaseError(ValueError):
    pass


def released_versions(changelog: str) -> list[str]:
    """Released versions in file order (newest first by convention)."""

    return [match.group(1) for line in changelog.splitlines() if (match := HEADING_RE.match(line))]


def changelog_section(changelog: str, version: str) -> str:
    lines = changelog.splitlines()
    start = next((i for i, line in enumerate(lines) if (m := HEADING_RE.match(line)) and m.group(1) == version), None)
    if start is None:
        raise ReleaseError(f"CHANGELOG.md has no '## {version}' section")
    end = next((i for i in range(start + 1, len(lines)) if lines[i].startswith("## ")), len(lines))
    body = "\n".join(lines[start + 1:end]).strip()
    if not body:
        raise ReleaseError(f"CHANGELOG.md section {version} is empty")
    return body + "\n"


def release_notes(tag: str, changelog: str, version: str = __version__) -> str:
    match = TAG_RE.fullmatch(tag)
    if match is None:
        raise ReleaseError("tag must look like vMAJOR.MINOR.PATCH")
    if match.group(1) != version:
        raise ReleaseError(f"tag {tag} does not match agent_runtime.__version__ {version}")
    return changelog_section(changelog, version) + FOOTER


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8")
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tag", required=True)
    parser.add_argument("--output")
    args = parser.parse_args(argv)
    try:
        notes = release_notes(args.tag, (ROOT / "CHANGELOG.md").read_text(encoding="utf-8"))
    except ReleaseError as exc:
        print(f"Release refused: {exc}", file=sys.stderr)
        return 1
    if args.output:
        Path(args.output).write_text(notes, encoding="utf-8")
    else:
        sys.stdout.write(notes)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
