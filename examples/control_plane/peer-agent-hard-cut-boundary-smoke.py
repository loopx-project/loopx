#!/usr/bin/env python3
"""Keep hierarchy tokens confined to the explicit peer migration boundary."""

from __future__ import annotations

import re
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
from examples.legacy_dashboard_paths import legacy_dashboard_dir  # noqa: E402


def legacy_dashboard_scan_targets(
    repo_root: Path = REPO_ROOT,
) -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    """Return legacy dashboard scan roots and files while the retired tree exists."""
    dashboard_dir = legacy_dashboard_dir(repo_root)
    if not dashboard_dir.is_dir():
        return (), ()
    return (
        (dashboard_dir / "src", dashboard_dir / "smoke"),
        (dashboard_dir / "README.md",),
    )


_LEGACY_DASHBOARD_SCAN_ROOTS, _LEGACY_DASHBOARD_SCAN_FILES = legacy_dashboard_scan_targets(
    REPO_ROOT
)
SCAN_ROOTS = (
    REPO_ROOT / "loopx",
    REPO_ROOT / "docs",
    REPO_ROOT / "skills",
    *_LEGACY_DASHBOARD_SCAN_ROOTS,
    REPO_ROOT / "examples" / "fixtures",
)
SCAN_FILES = (
    REPO_ROOT / "README.md",
    REPO_ROOT / "README.zh-CN.md",
    REPO_ROOT / "docs/development/contributor-tasks.md",
    *_LEGACY_DASHBOARD_SCAN_FILES,
    REPO_ROOT / "examples" / "status.example.json",
    REPO_ROOT / "examples" / "registry.example.json",
    REPO_ROOT / "examples" / "peer-agent-task-orchestration.registry.example.json",
    REPO_ROOT / "examples" / "complex-project-readonly-map.example.json",
    REPO_ROOT / "examples" / "dashboard-frontstage-browser-smoke.mjs",
    REPO_ROOT / "examples" / "dashboard-home-browser-smoke.mjs",
)
ALLOWED_LEGACY_PATHS = {
    REPO_ROOT / "loopx" / "control_plane" / "agents" / "legacy_migration.py",
    REPO_ROOT / "loopx" / "control_plane" / "todos" / "contract.py",
    REPO_ROOT / "loopx" / "control_plane" / "todos" / "text.py",
    REPO_ROOT / "loopx" / "control_plane" / "todos" / "legacy_continuation_policy_migration.ts",
    REPO_ROOT / "docs" / "reference" / "protocols" / "peer-agent-runtime-v1.md",
    REPO_ROOT / "docs" / "project-agent-todo-contract.md",
    REPO_ROOT / "docs" / "product" / "foundations" / "agent-profile-contract.md",
}
LEGACY_PATTERN = re.compile(
    r"\bprimary_agent\b|\bprimary_review\b|\bside_agent\b|\bhandoff_agent\b|"
    r"\bagent_profile_v0\b|\bprimary_checkout\b|"
    r"\bprimary agent\b|\bside agent\b|\bside-agent\b|\bmain controller\b|"
    r"controller/sub-agent|controller-subagent|"
    r'"role"\s*:\s*"(?:controller|subagent)"',
    re.IGNORECASE,
)
LEGACY_STABLE_IDENTIFIERS = ("showcase-side-agent-self-iteration",)


def hierarchy_scan_line(path: Path, line: str) -> str:
    # The source decoder diagnoses these retired values; it never admits them.
    if (path == REPO_ROOT / "loopx/control_plane/todos/read_codec.ts"
            and line.strip() == '["removed_continuation_policy", ["primary_review", "review_handoff"]]] as const) {'):
        return line.replace('"primary_review"', '').replace('"review_handoff"', '')
    return line


def candidate_files() -> list[Path]:
    files = list(SCAN_FILES)
    for root in SCAN_ROOTS:
        for path in root.rglob("*"):
            if not path.is_file() or "archive" in path.parts:
                continue
            if path.suffix.lower() not in {".py", ".md", ".json", ".html", ".ts", ".tsx", ".mjs"}:
                continue
            files.append(path)
    return sorted(set(files))


def main() -> int:
    for token in (
        "primary_agent",
        "primary_review",
        "side_agent",
        "handoff_agent",
        "agent_profile_v0",
        "primary_checkout",
        "main controller",
        "controller/sub-agent",
        "controller-subagent",
        '"role": "controller"',
        '"role": "subagent"',
    ):
        assert LEGACY_PATTERN.search(token), token
    # Owning a domain resource does not describe an Agent hierarchy.
    for domain_term in (
        "primary_reviewers",
        "primary_review_score",
        "The benchmark controller owns the worker lock.",
        "One controller owns control dialogue.",
    ):
        assert not LEGACY_PATTERN.search(domain_term), domain_term

    decoder = REPO_ROOT / "loopx/control_plane/todos/read_codec.ts"
    assert LEGACY_PATTERN.search(hierarchy_scan_line(decoder, 'const policy = "primary_review";'))
    assert LEGACY_PATTERN.search(hierarchy_scan_line(REPO_ROOT / "other.ts",
        '["removed_continuation_policy", ["primary_review", "review_handoff"]]] as const) {'))

    violations: list[str] = []
    for path in candidate_files():
        if path in ALLOWED_LEGACY_PATHS:
            continue
        text = path.read_text(encoding="utf-8")
        for line_number, line in enumerate(text.splitlines(), start=1):
            scan_line = hierarchy_scan_line(path, line)
            for identifier in LEGACY_STABLE_IDENTIFIERS:
                scan_line = scan_line.replace(identifier, "")
            if LEGACY_PATTERN.search(scan_line):
                violations.append(f"{path.relative_to(REPO_ROOT)}:{line_number}: {line.strip()}")
    assert not violations, "legacy agent hierarchy escaped migration boundary:\n" + "\n".join(
        violations[:40]
    )
    print("peer-agent-hard-cut-boundary-smoke ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
