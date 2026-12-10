"""Verify legacy dashboard path resolution across deprecation migration states."""
from __future__ import annotations

from pathlib import Path

from tests.legacy_dashboard_paths import (
    LEGACY_DASHBOARD_CANDIDATES,
    legacy_dashboard_dir,
    legacy_dashboard_relpath,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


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
