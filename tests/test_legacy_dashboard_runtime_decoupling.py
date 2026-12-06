"""Verify runtime, PR review, E2E, and demo surfaces remain decoupled from legacy dashboard paths."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from loopx.capabilities.pr_review_queue.review_contract import build_review_plan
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
    assert "apps/workbench/packages/web/" in UI_PREFIXES
    assert "apps/workbench/" not in UI_PREFIXES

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


def test_pr_review_cli_fixture_preserves_workbench_daemon_runtime_plan_and_deprecated_ui_gate(
    tmp_path: Path,
):
    fixture = {
        "repository": "owner/repo",
        "pull_requests": [
            {
                "number": 9001,
                "title": "fix(workbench-daemon): steward inbox acknowledgement",
                "url": "https://github.com/owner/repo/pull/9001",
                "author": {"login": "tester"},
                "baseRefName": "main",
                "headRefName": "codex/workbench-daemon-fix",
                "headRefOid": "1" * 40,
                "createdAt": "2026-12-06T12:00:00Z",
                "updatedAt": "2026-12-06T12:05:00Z",
                "isDraft": False,
                "reviewDecision": "REVIEW_REQUIRED",
                "mergeStateStatus": "CLEAN",
                "body": "Daemon runtime fix with no UI changes.",
                "changedFiles": 1,
                "additions": 12,
                "deletions": 3,
                "files": [
                    {
                        "path": "apps/workbench/packages/daemon/src/steward-inbox.ts",
                        "additions": 12,
                        "deletions": 3,
                    }
                ],
                "commits": [
                    {
                        "messageHeadline": "fix(workbench-daemon): steward inbox",
                        "authoredDate": "2026-12-06T12:00:00Z",
                        "committedDate": "2026-12-06T12:00:00Z",
                    }
                ],
                "statusCheckRollup": [
                    {"name": "build", "status": "COMPLETED", "conclusion": "SUCCESS"}
                ],
            },
            {
                "number": 9002,
                "title": "style(dashboard): tweak deprecated layout spacing",
                "url": "https://github.com/owner/repo/pull/9002",
                "author": {"login": "tester"},
                "baseRefName": "main",
                "headRefName": "codex/deprecated-dashboard-ui",
                "headRefOid": "2" * 40,
                "createdAt": "2026-12-06T12:01:00Z",
                "updatedAt": "2026-12-06T12:06:00Z",
                "isDraft": False,
                "reviewDecision": "REVIEW_REQUIRED",
                "mergeStateStatus": "CLEAN",
                "body": "Adjusts deprecated dashboard view without screenshots.",
                "changedFiles": 1,
                "additions": 8,
                "deletions": 2,
                "files": [
                    {
                        "path": "deprecated/dashboard/src/App.tsx",
                        "additions": 8,
                        "deletions": 2,
                    }
                ],
                "commits": [
                    {
                        "messageHeadline": "style(dashboard): spacing",
                        "authoredDate": "2026-12-06T12:01:00Z",
                        "committedDate": "2026-12-06T12:01:00Z",
                    }
                ],
                "statusCheckRollup": [
                    {"name": "build", "status": "COMPLETED", "conclusion": "SUCCESS"}
                ],
            },
            {
                "number": 9003,
                "title": "feat(workbench-web): refine goal header",
                "url": "https://github.com/owner/repo/pull/9003",
                "author": {"login": "tester"},
                "baseRefName": "main",
                "headRefName": "codex/workbench-web-ui",
                "headRefOid": "3" * 40,
                "createdAt": "2026-12-06T12:02:00Z",
                "updatedAt": "2026-12-06T12:07:00Z",
                "isDraft": False,
                "reviewDecision": "REVIEW_REQUIRED",
                "mergeStateStatus": "CLEAN",
                "body": "![after](https://user-images.githubusercontent.com/1/after.png)",
                "changedFiles": 1,
                "additions": 6,
                "deletions": 1,
                "files": [
                    {
                        "path": "apps/workbench/packages/web/src/components/GoalDetails.tsx",
                        "additions": 6,
                        "deletions": 1,
                    }
                ],
                "commits": [
                    {
                        "messageHeadline": "feat(workbench-web): refine header",
                        "authoredDate": "2026-12-06T12:02:00Z",
                        "committedDate": "2026-12-06T12:02:00Z",
                    }
                ],
                "statusCheckRollup": [
                    {"name": "build", "status": "COMPLETED", "conclusion": "SUCCESS"}
                ],
            },
        ],
    }
    fixture_path = tmp_path / "pr-review-fixture.json"
    fixture_path.write_text(json.dumps(fixture), encoding="utf-8")
    out = subprocess.check_output(
        [
            sys.executable,
            "-m",
            "loopx.cli",
            "--runtime-root",
            str(tmp_path / "runtime"),
            "--format",
            "json",
            "pr-review",
            "--fixture",
            str(fixture_path),
        ],
        text=True,
    )
    payload = json.loads(out)
    by_number = {item["number"]: item for item in payload["pull_requests"]}
    seq_by_number = {
        entry["number"]: entry
        for entry in payload["review_groups"]["unmerged"]["review_sequence"]
    }

    daemon_item = by_number[9001]
    assert daemon_item["areas"] == {"product_runtime": 1}
    assert seq_by_number[9001]["review_depth"] == "runtime_behavior_review"
    assert daemon_item["pr_body_visual_evidence"]["required"] is False
    daemon_plan = build_review_plan(daemon_item)
    assert daemon_plan["applicability"]["domain_neutrality_required"] is True
    assert daemon_plan["applicability"]["guidance_vs_obligation_required"] is True
    assert "domain_neutrality" in daemon_plan["required_evidence_ids"]
    assert "guidance_vs_obligation" in daemon_plan["required_evidence_ids"]

    deprecated_ui_item = by_number[9002]
    assert deprecated_ui_item["areas"] == {"app_or_ui_surface": 1}
    assert deprecated_ui_item["pr_body_visual_evidence"]["required"] is True
    assert deprecated_ui_item["pr_body_visual_evidence"]["status"] == "missing"

    workbench_web_item = by_number[9003]
    assert workbench_web_item["areas"] == {"app_or_ui_surface": 1}
    assert workbench_web_item["pr_body_visual_evidence"]["required"] is True
    assert workbench_web_item["pr_body_visual_evidence"]["status"] == "present"
