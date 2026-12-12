"""Unit tests for legacy dashboard path resolvers shared by examples smokes."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "examples") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "examples"))

from legacy_dashboard_paths import legacy_dashboard_dir, legacy_dashboard_relpath  # noqa: E402


def test_python_legacy_dashboard_paths_prefers_deprecated_then_legacy(tmp_path: Path) -> None:
    # Default fallback when neither exists
    assert legacy_dashboard_relpath(tmp_path) == "apps/presentation/dashboard"
    assert legacy_dashboard_dir(tmp_path) == tmp_path / "apps/presentation/dashboard"

    # Active legacy path when only apps/presentation/dashboard exists
    legacy = tmp_path / "apps/presentation/dashboard"
    legacy.mkdir(parents=True)
    (legacy / "package.json").write_text("{}", encoding="utf-8")
    assert legacy_dashboard_relpath(tmp_path) == "apps/presentation/dashboard"

    # Precedence shifts once deprecated/dashboard carries package.json
    deprecated = tmp_path / "deprecated/dashboard"
    deprecated.mkdir(parents=True)
    (deprecated / "package.json").write_text("{}", encoding="utf-8")
    assert legacy_dashboard_relpath(tmp_path) == "deprecated/dashboard"
    assert legacy_dashboard_dir(tmp_path) == deprecated


def test_mjs_legacy_dashboard_paths_matches_python_precedence(tmp_path: Path) -> None:
    helper = (REPO_ROOT / "examples/legacy-dashboard-paths.mjs").as_uri()
    script = (
        f'import {{ legacyDashboardRelpath, legacyDashboardPath }} from "{helper}";'
        f'const root = {json.dumps(str(tmp_path))};'
        'console.log(JSON.stringify({rel: legacyDashboardRelpath(root), pkg: legacyDashboardPath(root, "package.json")}));'
    )

    def _run() -> dict[str, str]:
        out = subprocess.check_output(["node", "--input-type=module", "-e", script], text=True)
        return json.loads(out)

    assert _run()["rel"] == "apps/presentation/dashboard"

    legacy = tmp_path / "apps/presentation/dashboard"
    legacy.mkdir(parents=True)
    (legacy / "package.json").write_text("{}", encoding="utf-8")
    assert _run()["rel"] == "apps/presentation/dashboard"

    deprecated = tmp_path / "deprecated/dashboard"
    deprecated.mkdir(parents=True)
    (deprecated / "package.json").write_text("{}", encoding="utf-8")
    res = _run()
    assert res["rel"] == "deprecated/dashboard"
    assert res["pkg"] == str(deprecated / "package.json")


def test_peer_hard_cut_boundary_smoke_resolves_legacy_dashboard_targets(tmp_path: Path) -> None:
    smoke_path = REPO_ROOT / "examples/control_plane/peer-agent-hard-cut-boundary-smoke.py"
    spec = importlib.util.spec_from_file_location("peer_agent_hard_cut_boundary_smoke", smoke_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    # Current checkout resolves the relocated deprecated/dashboard targets.
    current_dashboard = legacy_dashboard_dir(REPO_ROOT)
    assert current_dashboard == REPO_ROOT / "deprecated/dashboard"
    assert current_dashboard / "src" in module.SCAN_ROOTS
    assert current_dashboard / "smoke" in module.SCAN_ROOTS
    assert current_dashboard / "README.md" in module.SCAN_FILES

    # Absent retired dashboard directory omits only legacy dashboard targets.
    assert module.legacy_dashboard_scan_targets(tmp_path) == ((), ())

    # Original layout is scanned when only apps/presentation/dashboard exists.
    legacy = tmp_path / "apps/presentation/dashboard"
    legacy.mkdir(parents=True)
    (legacy / "package.json").write_text("{}", encoding="utf-8")
    assert module.legacy_dashboard_scan_targets(tmp_path) == (
        (legacy / "src", legacy / "smoke"),
        (legacy / "README.md",),
    )

    # Relocated deprecated/dashboard takes precedence once present.
    deprecated = tmp_path / "deprecated/dashboard"
    deprecated.mkdir(parents=True)
    (deprecated / "package.json").write_text("{}", encoding="utf-8")
    assert module.legacy_dashboard_scan_targets(tmp_path) == (
        (deprecated / "src", deprecated / "smoke"),
        (deprecated / "README.md",),
    )
