"""Verify runtime, PR review, E2E, and demo surfaces remain decoupled from legacy dashboard paths."""

from __future__ import annotations

import importlib.util
import os
import subprocess
from pathlib import Path

import pytest

from loopx.capabilities.pr_review_queue.visual_assessment import (
    assess_pr_body_visual_evidence,
    ui_presentation_paths,
)
from loopx.control_plane.runtime.promotion_readiness import (
    PROMOTION_READINESS_RECOMMENDED_ACTION_DASHBOARD_SKIPPED,
)
import loopx.demo as demo_module
from loopx.demo import _legacy_dashboard_relpath, run_demo
from loopx.pr_review import UI_PREFIXES

REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_workbench_e2e_module():
    path = REPO_ROOT / "apps/workbench/packages/e2e/test/loopx-goal-journey.py"
    spec = importlib.util.spec_from_file_location("loopx_workbench_e2e_journey", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_pr_review_and_visual_evidence_cover_deprecated_dashboard_and_workbench():
    assert "apps/presentation/dashboard/" in UI_PREFIXES
    assert "deprecated/dashboard/" in UI_PREFIXES
    assert "apps/workbench/" in UI_PREFIXES

    assert ui_presentation_paths(
        [
            "deprecated/dashboard/src/App.tsx",
            "deprecated/dashboard/src/App.test.tsx",
            "apps/workbench/src/Main.tsx",
            "docs/README.md",
        ]
    ) == [
        "deprecated/dashboard/src/App.tsx",
        "apps/workbench/src/Main.tsx",
    ]

    missing = assess_pr_body_visual_evidence(
        "Refactored layout without screenshots.",
        ["deprecated/dashboard/src/App.tsx"],
    )
    assert missing["required"] is True
    assert missing["status"] == "missing"
    assert missing["satisfied"] is False

    present = assess_pr_body_visual_evidence(
        "![after](https://user-images.githubusercontent.com/1/after.png)",
        ["deprecated/dashboard/src/App.tsx"],
    )
    assert present["required"] is True
    assert present["status"] == "present"
    assert present["satisfied"] is True


def test_demo_legacy_dashboard_relpath_resolves_both_layouts(tmp_path: Path):
    legacy = tmp_path / "apps/presentation/dashboard"
    legacy.mkdir(parents=True)
    (legacy / "package.json").write_text("{}\n", encoding="utf-8")
    assert _legacy_dashboard_relpath(tmp_path) == "apps/presentation/dashboard"

    deprecated = tmp_path / "deprecated/dashboard"
    deprecated.mkdir(parents=True)
    (deprecated / "package.json").write_text("{}\n", encoding="utf-8")
    assert _legacy_dashboard_relpath(tmp_path) == "deprecated/dashboard"


def test_workbench_e2e_resolves_legacy_dashboard_dir_across_layouts(tmp_path: Path):
    module = _load_workbench_e2e_module()
    legacy = tmp_path / "apps/presentation/dashboard"
    legacy.mkdir(parents=True)
    (legacy / "package.json").write_text("{}\n", encoding="utf-8")
    assert module._legacy_dashboard_dir(tmp_path) == legacy

    deprecated = tmp_path / "deprecated/dashboard"
    deprecated.mkdir(parents=True)
    (deprecated / "package.json").write_text("{}\n", encoding="utf-8")
    assert module._legacy_dashboard_dir(tmp_path) == deprecated


def test_promotion_readiness_skipped_message_avoids_hardcoded_legacy_path():
    assert "apps/presentation/dashboard" not in PROMOTION_READINESS_RECOMMENDED_ACTION_DASHBOARD_SKIPPED
    assert "legacy dashboard" in PROMOTION_READINESS_RECOMMENDED_ACTION_DASHBOARD_SKIPPED


def test_readme_hero_uses_shared_legacy_dashboard_resolver():
    render_source = (REPO_ROOT / "demo/workspace/readme-hero/render.mjs").read_text(encoding="utf-8")
    assert "legacyDashboardPath" in render_source
    assert "apps/presentation/dashboard" not in render_source

    hero_html = (REPO_ROOT / "demo/workspace/readme-hero/hero.html").read_text(encoding="utf-8")
    assert "../../../deprecated/dashboard/node_modules/@fontsource-variable/geist/" in hero_html
    assert "../../../apps/presentation/dashboard/node_modules/@fontsource-variable/geist/" in hero_html


@pytest.mark.parametrize(
    ("source_layout", "target_layout", "expected_relpath"),
    [
        ("deprecated/dashboard", "apps/presentation/dashboard", "apps/presentation/dashboard"),
        ("apps/presentation/dashboard", "deprecated/dashboard", "deprecated/dashboard"),
        (None, "deprecated/dashboard", "deprecated/dashboard"),
        ("deprecated/dashboard", None, "apps/presentation/dashboard"),
    ],
)
def test_run_demo_resolves_dashboard_command_against_target_checkout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    source_layout: str | None,
    target_layout: str | None,
    expected_relpath: str,
):
    fake_source = tmp_path / "running-source"
    fake_demo_file = fake_source / "loopx" / "demo.py"
    fake_demo_file.parent.mkdir(parents=True)
    fake_demo_file.write_text("# synthetic source root\n", encoding="utf-8")
    if source_layout is not None:
        src_dash = fake_source / source_layout
        src_dash.mkdir(parents=True)
        (src_dash / "package.json").write_text("{}\n", encoding="utf-8")

    fake_home = tmp_path / "home"
    fake_home.mkdir()
    if target_layout is not None:
        target_dash = fake_home / "loopx" / target_layout
        target_dash.mkdir(parents=True)
        (target_dash / "package.json").write_text("{}\n", encoding="utf-8")

    monkeypatch.setattr(demo_module, "__file__", str(fake_demo_file))
    monkeypatch.setenv("HOME", str(fake_home))
    monkeypatch.setenv("USERPROFILE", str(fake_home))

    demo_project = tmp_path / "demo-project"
    demo_runtime = tmp_path / "demo-runtime"
    payload = run_demo(
        project=demo_project,
        runtime_root=demo_runtime,
        goal_id="mixed-layout-demo",
        objective=demo_module.DEFAULT_DEMO_OBJECTIVE,
        user_todo=demo_module.DEFAULT_DEMO_USER_TODO,
        agent_todo=demo_module.DEFAULT_DEMO_AGENT_TODO,
    )
    assert payload["ok"] is True
    first_cmd = payload["dashboard_app_commands"][0]
    assert first_cmd == f"cd ~/loopx/{expected_relpath}"

    if target_layout is not None:
        proc = subprocess.run(
            ["bash", "-euo", "pipefail", "-c", f"{first_cmd} && pwd"],
            env={**os.environ, "HOME": str(fake_home)},
            capture_output=True,
            text=True,
            check=True,
        )
        assert Path(proc.stdout.strip()).resolve() == (fake_home / "loopx" / expected_relpath).resolve()
