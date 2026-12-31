from __future__ import annotations

import json
import runpy
from pathlib import Path

import pytest

from loopx.cli import main
from loopx.configure_goal import configure_goal
from loopx.chat.goal_configuration_api import _goal_capability_options
from loopx.capabilities.pr_review_queue.goal_configuration import (
    apply_change,
    configuration_summary,
    resolve_configuration,
)
from loopx.capabilities.pr_review_queue.machine_defaults import (
    normalize_pull_request_review_machine_defaults,
)


def test_ci_configuration_defaults_overrides_and_clear() -> None:
    machine = {
        "namespaces": {
            "pull_request_review": {
                "schema_version": "pull_request_review_machine_defaults_v0",
                "wait_for_ci": False,
                "review_priority": "owner-first",
            }
        }
    }
    assert resolve_configuration()["wait_for_ci"] is True
    assert resolve_configuration(machine_configuration=machine)["wait_for_ci"] is False
    goal = {}
    apply_change(goal, {"wait_for_ci": True}, clear=False)
    assert resolve_configuration(goal, machine)["wait_for_ci"] is True
    # An override is atomic, matching the generic capability editor contract.
    assert (
        resolve_configuration(goal, machine)["review_order"] == "forward"
    )
    apply_change(goal, None, clear=True)
    assert resolve_configuration(goal, machine)["wait_for_ci"] is False


@pytest.mark.parametrize("invalid", ["false", 0, None])
def test_ci_configuration_rejects_non_boolean_input(invalid) -> None:
    with pytest.raises(TypeError, match="boolean"):
        normalize_pull_request_review_machine_defaults(
            {
                "schema_version": "pull_request_review_machine_defaults_v0",
                "wait_for_ci": invalid,
            }
        )
    with pytest.raises(TypeError, match="boolean"):
        apply_change({}, {"wait_for_ci": invalid}, clear=False)


def test_review_reads_its_own_machine_policy_without_reconfiguring_siblings(tmp_path, capsys):
    runtime = tmp_path / "runtime"
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"goals": []}))
    config = runtime / "machine/configuration.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({
        "schema_version": "loopx_machine_configuration_v0",
        "namespaces": {
            "pull_request_review": {
                "schema_version": "pull_request_review_machine_defaults_v0",
                "wait_for_ci": False,
            },
            "steward_executor": {
                "schema_version": "steward_executor_machine_defaults_v1",
                "executor_endpoint": "future_executor",
            },
        },
    }))
    original = config.read_bytes()
    fixtures = runpy.run_path(str(Path(__file__).parents[1] / "test_pr_review_github_scan.py"))
    pr = fixtures["_merge_ready_pr"]()
    pr["statusCheckRollup"] = [{"name": "test", "status": "IN_PROGRESS"}]
    pr["review_thread_summary"] = {"complete": True, "total_count": 0, "unresolved_count": 0}
    fixture = tmp_path / "prs.json"
    fixture.write_text(json.dumps({"repository": "owner/repo", "pull_requests": [pr]}))
    code = main([
        "--registry", str(registry), "--runtime-root", str(runtime), "--format", "json", "pr-review",
        "--fixture", str(fixture),
    ])
    packet = json.loads(capsys.readouterr().out)
    assert code == 0, packet
    assert packet["request"]["review_configuration"]["wait_for_ci"] is False
    assert config.read_bytes() == original


def test_goal_editor_save_clear_and_cli_observe_the_same_policy(
    tmp_path, capsys
) -> None:
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "common_runtime_root": str(tmp_path / "runtime"),
                "goals": [
                    {"id": "review-goal", "repo": str(tmp_path), "status": "active"},
                    {"id": "other-goal", "repo": str(tmp_path), "status": "active"},
                ],
            }
        )
    )
    options = _goal_capability_options("pull_request_review", {"wait_for_ci": False})
    saved = configure_goal(
        registry_path=registry, goal_id="review-goal", execute=True, **options
    )
    assert saved["written"] is True
    goals = json.loads(registry.read_text())["goals"]
    assert configuration_summary(goals[0])["wait_for_ci"] is False
    assert configuration_summary(goals[1]) is None
    fixtures = runpy.run_path(
        str(Path(__file__).parents[1] / "test_pr_review_github_scan.py")
    )
    pr = fixtures["_merge_ready_pr"]()
    pr["statusCheckRollup"] = [{"name": "test", "status": "IN_PROGRESS"}]
    pr["review_thread_summary"] = {
        "complete": True,
        "total_count": 0,
        "unresolved_count": 0,
    }
    fixture = tmp_path / "prs.json"
    fixture.write_text(json.dumps({"repository": "owner/repo", "pull_requests": [pr]}))
    common = [
        "--registry",
        str(registry),
        "--format",
        "json",
        "pr-review",
        "--fixture",
        str(fixture),
    ]
    for goal_id, expected_status, expected_wait in [
        ("review-goal", 0, False),
        ("other-goal", 1, True),
    ]:
        code = main(
            [
                *common,
                "--goal-id",
                goal_id,
                "--self-merge-authorization", "unknown", "--check-merge-readiness",
                "4110@" + "a" * 40,
            ]
        )
        packet = json.loads(capsys.readouterr().out)
        assert code == expected_status, packet
        assert packet["wait_for_ci"] is expected_wait
    assert main([*common, "--goal-id", "review-goal"]) == 0
    packet = json.loads(capsys.readouterr().out)
    assert packet["request"]["review_configuration"]["wait_for_ci"] is False
    assert "statusCheckRollup" not in str(
        packet["pull_requests"][0]["evidence_commands"]
    )
    contract = packet["agent_response_contract"]["review_execution_contract"]
    assert "not_consulted" in json.dumps(contract)
    cleared = configure_goal(
        registry_path=registry,
        goal_id="review-goal",
        execute=True,
        **_goal_capability_options("pull_request_review", None),
    )
    assert cleared["written"] is True
    assert configuration_summary(json.loads(registry.read_text())["goals"][0]) is None


@pytest.mark.parametrize("invalid", ["true", "false", 1, 0, None])
def test_anti_entropy_review_configuration_rejects_non_boolean_input(invalid) -> None:
    with pytest.raises(TypeError, match="anti_entropy_review must be a boolean"):
        normalize_pull_request_review_machine_defaults(
            {
                "schema_version": "pull_request_review_machine_defaults_v0",
                "anti_entropy_review": invalid,
            }
        )
    with pytest.raises(TypeError, match="anti_entropy_review must be a boolean"):
        apply_change({}, {"anti_entropy_review": invalid}, clear=False)


def test_persistent_slow_lane_anti_entropy_review_machine_goal_and_cli_overrides(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    runtime = tmp_path / "runtime"
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "common_runtime_root": str(runtime),
                "goals": [
                    {
                        "id": "personal-loopx-maintenance",
                        "repo": str(tmp_path),
                        "status": "active",
                        "coordination": {"registered_agents": ["review-a", "review-b"]},
                        "control_plane": {
                            "pull_request_review": {
                                "schema_version": "pull_request_review_goal_configuration_v0",
                                "wait_for_ci": False,
                                "review_order": "forward",
                                "repositories": ["loopx-project/loopx"],
                                "agent_orders": {"review-b": "reverse"},
                            }
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    # Public-safe fixture with one slow_lane PR (core control plane) and one fast_lane PR (docs)
    slow_pr = {
        "number": 9101,
        "title": "refactor(control-plane): update turn driver boundary",
        "url": "https://github.com/loopx-project/loopx/pull/9101",
        "state": "OPEN",
        "isDraft": False,
        "headRefName": "codex/slow-sample",
        "headRefOid": "b" * 40,
        "baseRefName": "main",
        "baseRefOid": "1" * 40,
        "author": {"login": "contributor"},
        "createdAt": "2026-12-20T01:00:00Z",
        "updatedAt": "2026-12-20T02:00:00Z",
        "additions": 260,
        "deletions": 20,
        "changedFiles": 4,
        "files": [
            {"path": "loopx/control_plane/turn_driver/executor.py", "additions": 260, "deletions": 20}
        ],
        "reviews": [],
        "comments": [],
        "labels": [],
    }
    fast_pr = {
        "number": 9102,
        "title": "docs: fix typo in README",
        "url": "https://github.com/loopx-project/loopx/pull/9102",
        "state": "OPEN",
        "isDraft": False,
        "headRefName": "codex/fast-sample",
        "headRefOid": "c" * 40,
        "baseRefName": "main",
        "baseRefOid": "1" * 40,
        "author": {"login": "contributor"},
        "createdAt": "2026-12-20T03:00:00Z",
        "updatedAt": "2026-12-20T04:00:00Z",
        "additions": 3,
        "deletions": 1,
        "changedFiles": 1,
        "files": [{"path": "docs/README.md", "additions": 3, "deletions": 1}],
        "reviews": [],
        "comments": [],
        "labels": [],
    }
    fixture = tmp_path / "prs.json"
    fixture.write_text(
        json.dumps({"repository": "loopx-project/loopx", "pull_requests": [slow_pr, fast_pr]}),
        encoding="utf-8",
    )

    def _run_pr_review(*extra: str) -> dict:
        code = main(
            [
                "--registry",
                str(registry),
                "--runtime-root",
                str(runtime),
                "--format",
                "json",
                "pr-review",
                "--goal-id",
                "personal-loopx-maintenance",
                "--agent-id",
                "review-b",
                "--fixture",
                str(fixture),
                *extra,
            ]
        )
        assert code == 0
        return json.loads(capsys.readouterr().out)

    expected_ids = [
        "cross_stack_duplicate_implementation",
        "single_authority_source",
        "delete_first",
        "temporary_directory_ttl",
    ]

    # 1. Default off on unconfigured machine: neither slow_lane nor fast_lane gets checklist
    baseline = _run_pr_review()
    assert "anti_entropy_review" not in baseline["request"]["review_configuration"]
    assert baseline["request"]["review_configuration"]["wait_for_ci"] is False
    assert baseline["request"]["review_order"] == "reverse"
    by_num = {row["number"]: row for row in baseline["pull_requests"]}
    assert by_num[9101]["risk_lane"]["risk_lane"] == "slow_lane"
    assert by_num[9102]["risk_lane"]["risk_lane"] == "fast_lane"
    assert "anti_entropy_review_checklist" not in by_num[9101]["risk_lane"]
    assert "anti_entropy_review_checklist" not in by_num[9102]["risk_lane"]

    # 2. One-shot --anti-entropy-review works while machine stays unconfigured
    oneshot = _run_pr_review("--anti-entropy-review")
    oneshot_by_num = {row["number"]: row for row in oneshot["pull_requests"]}
    assert [
        item["id"] for item in oneshot_by_num[9101]["risk_lane"]["anti_entropy_review_checklist"]
    ] == expected_ids
    assert "anti_entropy_review_checklist" not in oneshot_by_num[9102]["risk_lane"]

    # 3. Persist machine anti_entropy_review=true through official machine-config preview + apply
    cfg_enable = tmp_path / "enable.json"
    cfg_enable.write_text(
        json.dumps(
            {
                "schema_version": "pull_request_review_machine_defaults_v0",
                "wait_for_ci": True,
                "review_order": "forward",
                "anti_entropy_review": True,
            }
        ),
        encoding="utf-8",
    )
    assert (
        main(
            [
                "--runtime-root",
                str(runtime),
                "--format",
                "json",
                "machine-config",
                "preview",
                "--namespace",
                "pull_request_review",
                "--config-json",
                str(cfg_enable),
            ]
        )
        == 0
    )
    preview = json.loads(capsys.readouterr().out)
    assert (
        main(
            [
                "--runtime-root",
                str(runtime),
                "--format",
                "json",
                "machine-config",
                "apply",
                "--namespace",
                "pull_request_review",
                "--config-json",
                str(cfg_enable),
                "--expected-plan-revision",
                preview["plan_revision"],
                "--execute",
            ]
        )
        == 0
    )
    applied = json.loads(capsys.readouterr().out)
    assert applied["ok"] is True

    # Without any CLI flag, review-b on personal-loopx-maintenance inherits anti_entropy_review=True
    # while preserving wait_for_ci=False, review_order=reverse, and repositories.
    enabled = _run_pr_review()
    assert enabled["request"]["review_configuration"]["anti_entropy_review"] is True
    assert enabled["request"]["review_configuration"]["wait_for_ci"] is False
    assert enabled["request"]["review_order"] == "reverse"
    assert enabled["request"]["review_configuration"]["repositories"] == ["loopx-project/loopx"]
    enabled_by_num = {row["number"]: row for row in enabled["pull_requests"]}
    checklist = enabled_by_num[9101]["risk_lane"]["anti_entropy_review_checklist"]
    assert [item["id"] for item in checklist] == expected_ids
    slow_notes = enabled_by_num[9101]["risk_notes"]
    assert any("[Slow-Lane Anti-Entropy Review]" in note for note in slow_notes)
    for item_id in expected_ids:
        assert any(f"[Slow-Lane Anti-Entropy:{item_id}]" in note for note in slow_notes)
    assert "anti_entropy_review_checklist" not in enabled_by_num[9102]["risk_lane"]
    assert not any("Anti-Entropy" in note for note in enabled_by_num[9102]["risk_notes"])

    # 4. One-shot --no-anti-entropy-review disables for one call without mutating machine config
    oneshot_off = _run_pr_review("--no-anti-entropy-review")
    oneshot_off_by_num = {row["number"]: row for row in oneshot_off["pull_requests"]}
    assert "anti_entropy_review_checklist" not in oneshot_off_by_num[9101]["risk_lane"]

    # 5. Goal override --no-pr-review-anti-entropy-review overrides machine=True
    assert (
        main(
            [
                "--registry",
                str(registry),
                "--runtime-root",
                str(runtime),
                "--format",
                "json",
                "configure-goal",
                "--goal-id",
                "personal-loopx-maintenance",
                "--no-pr-review-anti-entropy-review",
                "--execute",
            ]
        )
        == 0
    )
    capsys.readouterr()
    goal_off = _run_pr_review()
    assert goal_off["request"]["review_configuration"]["anti_entropy_review"] is False
    assert goal_off["request"]["review_configuration"]["wait_for_ci"] is False
    assert goal_off["request"]["review_order"] == "reverse"
    goal_off_by_num = {row["number"]: row for row in goal_off["pull_requests"]}
    assert "anti_entropy_review_checklist" not in goal_off_by_num[9101]["risk_lane"]

    # 6. Disabling at machine level restores off behavior after removing Goal override
    assert (
        main(
            [
                "--registry",
                str(registry),
                "--runtime-root",
                str(runtime),
                "--format",
                "json",
                "configure-goal",
                "--goal-id",
                "personal-loopx-maintenance",
                "--clear-pr-review-configuration",
                "--execute",
            ]
        )
        == 0
    )
    capsys.readouterr()
    cfg_disable = tmp_path / "disable.json"
    cfg_disable.write_text(
        json.dumps(
            {
                "schema_version": "pull_request_review_machine_defaults_v0",
                "wait_for_ci": True,
                "review_order": "forward",
                "anti_entropy_review": False,
            }
        ),
        encoding="utf-8",
    )
    assert (
        main(
            [
                "--runtime-root",
                str(runtime),
                "--format",
                "json",
                "machine-config",
                "preview",
                "--namespace",
                "pull_request_review",
                "--config-json",
                str(cfg_disable),
            ]
        )
        == 0
    )
    preview_off = json.loads(capsys.readouterr().out)
    assert (
        main(
            [
                "--runtime-root",
                str(runtime),
                "--format",
                "json",
                "machine-config",
                "apply",
                "--namespace",
                "pull_request_review",
                "--config-json",
                str(cfg_disable),
                "--expected-plan-revision",
                preview_off["plan_revision"],
                "--execute",
            ]
        )
        == 0
    )
    capsys.readouterr()
    disabled = _run_pr_review()
    assert disabled["request"]["review_configuration"]["anti_entropy_review"] is False
    disabled_by_num = {row["number"]: row for row in disabled["pull_requests"]}
    assert "anti_entropy_review_checklist" not in disabled_by_num[9101]["risk_lane"]
