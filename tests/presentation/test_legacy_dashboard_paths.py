"""Verify legacy dashboard path resolution across deprecation migration states."""
from __future__ import annotations

import json
import re
from pathlib import Path

from tests.legacy_dashboard_paths import (
    LEGACY_DASHBOARD_CANDIDATES,
    legacy_dashboard_dir,
    legacy_dashboard_relpath,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
_SMOKE_SOURCE_RE = re.compile(
    r"(?<![A-Za-z0-9_./-])(smoke/[A-Za-z0-9_./-]+\.(?:[mc]?js|tsx?|py|html))"
)
_EXAMPLE_SOURCE_RE = re.compile(
    r"(?<![A-Za-z0-9_./-])(\.\./\.\./examples/[A-Za-z0-9_./-]+\.(?:[mc]?js|py))"
)


def test_legacy_dashboard_paths_prefers_deprecated_manifest(tmp_path: Path) -> None:
    for rel in LEGACY_DASHBOARD_CANDIDATES:
        pkg = tmp_path / rel / "package.json"
        pkg.parent.mkdir(parents=True, exist_ok=True)
        pkg.write_text('{"name":"loopx-dashboard"}\n', encoding="utf-8")

    assert legacy_dashboard_relpath(tmp_path) == "deprecated/dashboard"
    assert legacy_dashboard_dir(tmp_path) == tmp_path / "deprecated/dashboard"


def test_legacy_dashboard_paths_falls_back_to_original_location(tmp_path: Path) -> None:
    pkg = tmp_path / "apps/presentation/dashboard/package.json"
    pkg.parent.mkdir(parents=True, exist_ok=True)
    pkg.write_text('{"name":"loopx-dashboard"}\n', encoding="utf-8")

    assert legacy_dashboard_relpath(tmp_path) == "apps/presentation/dashboard"
    assert legacy_dashboard_dir(tmp_path) == tmp_path / "apps/presentation/dashboard"


def test_legacy_dashboard_paths_resolves_current_checkout() -> None:
    resolved = legacy_dashboard_dir(REPO_ROOT)
    assert (resolved / "package.json").is_file()


def test_legacy_dashboard_package_scripts_target_existing_files() -> None:
    dashboard_dir = legacy_dashboard_dir(REPO_ROOT)
    package_json = json.loads((dashboard_dir / "package.json").read_text(encoding="utf-8"))
    scripts = package_json.get("scripts", {})
    assert isinstance(scripts, dict) and scripts

    missing: list[str] = []
    for name, command in sorted(scripts.items()):
        assert isinstance(command, str)
        for rel in _SMOKE_SOURCE_RE.findall(command):
            if not (dashboard_dir / rel).is_file():
                missing.append(f"{name}: {rel}")
        for rel in _EXAMPLE_SOURCE_RE.findall(command):
            if not (dashboard_dir / rel).resolve().is_file():
                missing.append(f"{name}: {rel}")

    assert not missing, f"dangling legacy dashboard package scripts: {missing}"


def test_legacy_dashboard_doc_referenced_smoke_assets_exist() -> None:
    dashboard_dir = legacy_dashboard_dir(REPO_ROOT)
    guide = (REPO_ROOT / "docs/reference/canonical-lease-renew.md").read_text(encoding="utf-8")
    for rel in (
        "smoke/assets/todo-lifecycle/before-deferred.png",
        "smoke/assets/todo-lifecycle/after-deferred.png",
    ):
        assert rel in guide
        assert (dashboard_dir / rel).is_file(), f"missing doc-referenced asset: {rel}"


def test_legacy_dashboard_recovery_commands_retained() -> None:
    dashboard_dir = legacy_dashboard_dir(REPO_ROOT)
    scripts = json.loads((dashboard_dir / "package.json").read_text(encoding="utf-8"))["scripts"]
    # Keep the behavior checks reachable even if both a script and its file disappear.
    for name, source in (
        ("goal-created-session", "goal-created-session-smoke.ts"),
        ("conversation-input", "conversation-input-smoke.ts"),
        ("chat-route", "chat-route-smoke.ts"),
        ("chat-stream-stall", "chat-stream-stall-smoke.ts"),
    ):
        assert f"smoke/{source}" in _SMOKE_SOURCE_RE.findall(scripts[f"smoke:{name}"])
    # The regular workspace run covers bound drafts, steering and queued edits together.
    assert "npm run smoke:conversation-input" in [
        step.strip() for step in scripts["smoke:personal-workspace:checks"].split("&&")
    ]
