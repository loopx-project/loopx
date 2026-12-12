#!/usr/bin/env python3
"""Smoke-test promotion canary dashboard-boundary planning."""

from __future__ import annotations

import importlib.util
import sys
import tempfile
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
from examples.legacy_dashboard_paths import legacy_dashboard_dir  # noqa: E402

CANARY_PATH = REPO_ROOT / "examples" / "canary" / "canary-promotion-readiness-smoke.py"
DASHBOARD_PATH = REPO_ROOT / "examples" / "dashboard-demo-readiness-smoke.py"


def load_canary_module():
    spec = importlib.util.spec_from_file_location(
        "canary_promotion_readiness_smoke",
        CANARY_PATH,
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_dashboard_module():
    spec = importlib.util.spec_from_file_location(
        "dashboard_demo_readiness_smoke",
        DASHBOARD_PATH,
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main() -> int:
    canary = load_canary_module()
    dashboard = load_dashboard_module()
    assert dashboard.missing_dependency_exit_code(require_dependencies=False) == 0
    assert dashboard.missing_dependency_exit_code(require_dependencies=True) == 1
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        release_dashboard = root / "release" / "apps" / "presentation" / "dashboard"
        source_dashboard = root / "source" / "apps" / "presentation" / "dashboard"
        source_dashboard.mkdir(parents=True)
        (source_dashboard / "package.json").write_text("{}\n", encoding="utf-8")

        auto_release = canary.dashboard_readiness_plan(dashboard_dir=release_dashboard)
        assert auto_release["status"] == "skip", auto_release
        assert "apps/presentation/dashboard is not present" in auto_release["reason"], auto_release

        required_release = canary.dashboard_readiness_plan(
            dashboard_dir=release_dashboard,
            dashboard_mode="require",
        )
        assert required_release["status"] == "fail", required_release

        browser_release = canary.dashboard_readiness_plan(
            dashboard_dir=release_dashboard,
            include_browser=True,
        )
        assert browser_release["status"] == "fail", browser_release

        skipped_release = canary.dashboard_readiness_plan(
            dashboard_dir=release_dashboard,
            dashboard_mode="skip",
            include_browser=True,
        )
        assert skipped_release["status"] == "skip", skipped_release
        assert skipped_release["reason"] == "dashboard readiness explicitly skipped", skipped_release

        source_plan = canary.dashboard_readiness_plan(dashboard_dir=source_dashboard)
        assert source_plan["status"] == "run", source_plan
        assert "--require-dependencies" in source_plan["command"], source_plan
        assert "--skip-browser" in source_plan["command"], source_plan

        source_browser_plan = canary.dashboard_readiness_plan(
            dashboard_dir=source_dashboard,
            include_browser=True,
        )
        assert source_browser_plan["status"] == "run", source_browser_plan
        assert "--require-dependencies" in source_browser_plan["command"], source_browser_plan
        assert "--skip-browser" not in source_browser_plan["command"], source_browser_plan

        relocated_missing = root / "release" / "deprecated" / "dashboard"
        relocated_auto_skip = canary.dashboard_readiness_plan(dashboard_dir=relocated_missing)
        assert relocated_auto_skip["status"] == "skip", relocated_auto_skip
        assert "deprecated/dashboard is not present" in relocated_auto_skip["reason"], relocated_auto_skip
        relocated_req_fail = canary.dashboard_readiness_plan(
            dashboard_dir=relocated_missing,
            dashboard_mode="require",
        )
        assert relocated_req_fail["status"] == "fail", relocated_req_fail

        relocated_source = root / "source" / "deprecated" / "dashboard"
        relocated_source.mkdir(parents=True)
        (relocated_source / "package.json").write_text("{}\n", encoding="utf-8")
        assert canary.dashboard_readiness_plan(dashboard_dir=relocated_source)["status"] == "run"
        assert (
            canary.dashboard_readiness_plan(
                dashboard_dir=relocated_source,
                dashboard_mode="require",
            )["status"]
            == "run"
        )

        # Match the actual layout of REPO_ROOT: source checkouts ship the relocated
        # dashboard, while installed release snapshots intentionally omit it.
        expected_dashboard = legacy_dashboard_dir(REPO_ROOT)
        assert canary.DASHBOARD_DIR == expected_dashboard, canary.DASHBOARD_DIR
        has_repo_dashboard = (expected_dashboard / "package.json").is_file()
        auto_repo_plan = canary.dashboard_readiness_plan()
        require_repo_plan = canary.dashboard_readiness_plan(dashboard_mode="require")
        skip_repo_plan = canary.dashboard_readiness_plan(dashboard_mode="skip")
        if has_repo_dashboard:
            assert auto_repo_plan["status"] == "run", auto_repo_plan
            assert require_repo_plan["status"] == "run", require_repo_plan
        else:
            assert auto_repo_plan["status"] == "skip", auto_repo_plan
            assert require_repo_plan["status"] == "fail", require_repo_plan
        assert skip_repo_plan["status"] == "skip", skip_repo_plan

    print("canary-promotion-readiness-boundary-smoke ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
