from __future__ import annotations

import json
import runpy
from pathlib import Path

import pytest

import loopx.cli_commands.pr_review as pr_review_cli_module
from loopx.capabilities.pr_review_queue.core import (
    build_pull_request_review_queue_observation,
)
from loopx.capabilities.pr_review_queue.goal_configuration import (
    apply_change,
    resolve_configuration,
)
from loopx.capabilities.pr_review_queue.result_check import check_review_result
from loopx.capabilities.pr_review_queue.review_body import public_redaction_errors
from loopx.capabilities.pr_review_queue.review_contract import (
    PRIVATE_VERIFY_TREES_MOUNT_ENV,
    build_review_plan,
    resolve_private_verify_tree_mount,
)
from loopx.cli import main


def _base_pr(number: int, *, author: str, ready_at: str, head_char: str) -> dict:
    make = runpy.run_path(
        str(Path(__file__).parents[1] / "test_pr_review_github_scan.py")
    )["_queue_pr"]
    row = make(number, author=author, ready_at=ready_at, updated_at=ready_at)
    row["headRefOid"] = head_char * 40
    row["url"] = f"https://github.com/example/repo/pull/{number}"
    return row


def test_configure_goal_pr_review_repos_and_clear_preserves_agent_orders(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "common_runtime_root": str(tmp_path / "runtime"),
                "goals": [
                    {
                        "id": "vt-goal",
                        "repo": str(tmp_path),
                        "coordination": {
                            "registered_agents": ["review-a", "review-b"]
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    common = ["--registry", str(registry), "--format", "json"]
    assert (
        main(
            [
                *common,
                "configure-goal",
                "--goal-id",
                "vt-goal",
                "--pr-review-wait-for-ci",
                "--pr-review-agent-order",
                "review-a=reverse",
                "--pr-review-agent-order",
                "review-b=forward",
                "--pr-review-repo",
                "LoopX-Project/loopx",
                "--pr-review-repo",
                "loopx-project/loopx-verify-trees",
                "--execute",
            ]
        )
        == 0
    )
    capsys.readouterr()
    saved = json.loads(registry.read_text(encoding="utf-8"))["goals"][0][
        "control_plane"
    ]["pull_request_review"]
    assert saved["repositories"] == [
        "loopx-project/loopx",
        "loopx-project/loopx-verify-trees",
    ]
    assert saved["agent_orders"] == {"review-a": "reverse", "review-b": "forward"}

    with pytest.raises(ValueError, match="repositories"):
        apply_change({}, {"repositories": ["https://github.com/a/b"]}, clear=False)

    assert (
        main(
            [
                *common,
                "configure-goal",
                "--goal-id",
                "vt-goal",
                "--clear-pr-review-repos",
                "--execute",
            ]
        )
        == 0
    )
    capsys.readouterr()
    cleared = json.loads(registry.read_text(encoding="utf-8"))["goals"][0][
        "control_plane"
    ]["pull_request_review"]
    assert cleared["repositories"] == []
    assert cleared["agent_orders"] == {"review-a": "reverse", "review-b": "forward"}
    assert resolve_configuration({}) == {
        "wait_for_ci": True,
        "review_order": "forward",
        "order_source": "capability_default",
        "agent_id": None,
    }


def test_multirepo_scan_ordering_collision_and_single_repo_default_off_parity(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    monkeypatch.delenv(PRIVATE_VERIFY_TREES_MOUNT_ENV, raising=False)
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "common_runtime_root": str(tmp_path / "runtime"),
                "goals": [
                    {
                        "id": "dual",
                        "repo": str(tmp_path),
                        "coordination": {
                            "registered_agents": ["review-a", "review-b"]
                        },
                    },
                    {
                        "id": "single",
                        "repo": str(tmp_path),
                        "coordination": {
                            "registered_agents": ["review-a", "review-b"]
                        },
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    common = [
        "--registry",
        str(registry),
        "--runtime-root",
        str(tmp_path / "runtime"),
        "--format",
        "json",
    ]
    assert (
        main(
            [
                *common,
                "configure-goal",
                "--goal-id",
                "dual",
                "--no-pr-review-wait-for-ci",
                "--pr-review-agent-order",
                "review-a=reverse",
                "--pr-review-agent-order",
                "review-b=forward",
                "--pr-review-repo",
                "loopx-project/loopx",
                "--pr-review-repo",
                "loopx-project/loopx-verify-trees",
                "--execute",
            ]
        )
        == 0
    )
    capsys.readouterr()

    pr_loopx = _base_pr(1, author="other", ready_at="2026-09-01T00:00:00Z", head_char="1")
    pr_loopx["url"] = "https://github.com/loopx-project/loopx/pull/1"
    pr_vt = _base_pr(1, author="other", ready_at="2026-09-02T00:00:00Z", head_char="2")
    pr_vt["url"] = "https://github.com/loopx-project/loopx-verify-trees/pull/1"
    by_repo = {
        "loopx-project/loopx": [pr_loopx],
        "loopx-project/loopx-verify-trees": [pr_vt],
    }

    scan_calls: list[str | None] = []

    def fake_scan_prs(*, repo: str | None, **kwargs):
        del kwargs
        scan_calls.append(repo)
        rows = [dict(item) for item in by_repo.get(repo or "", [])]
        return {
            "schema_version": "pr_review_source_scan_v0",
            "complete": True,
            "pull_requests": rows,
            "states": [
                {
                    "state": "open",
                    "fetch_limit": 101,
                    "fetched_count": len(rows),
                    "included_after_window": len(rows),
                    "detail_read_failures": 0,
                    "source_saturated": False,
                    "source_read_valid": True,
                }
            ],
        }

    monkeypatch.setattr(pr_review_cli_module, "scan_github_pull_requests", fake_scan_prs)
    monkeypatch.setattr(
        pr_review_cli_module, "resolve_current_github_login", lambda: "reviewer"
    )
    monkeypatch.setattr(
        pr_review_cli_module,
        "resolve_current_github_repository",
        lambda: "loopx-project/loopx",
    )

    # review-a: reverse ordering across both repos (newer repo2 PR #1 first, older repo1 PR #1 second).
    assert (
        main(
            [
                *common,
                "pr-review",
                "--goal-id",
                "dual",
                "--agent-id",
                "review-a",
                "--autonomous-observation",
            ]
        )
        == 0
    )
    packet_a = json.loads(capsys.readouterr().out)
    assert scan_calls == ["loopx-project/loopx", "loopx-project/loopx-verify-trees"]
    assert packet_a["request"]["repositories"] == [
        "loopx-project/loopx",
        "loopx-project/loopx-verify-trees",
    ]
    assert [row["repository"] for row in packet_a["review_sequence"]] == [
        "loopx-project/loopx-verify-trees",
        "loopx-project/loopx",
    ]
    assert packet_a["pull_requests"][0]["review_plan"]["target"]["repository"] == (
        "loopx-project/loopx-verify-trees"
    )
    assert packet_a["pull_requests"][0]["review_plan"]["result_template"][
        "target_repository"
    ] == "loopx-project/loopx-verify-trees"
    assert "--repo loopx-project/loopx-verify-trees" in packet_a["pull_requests"][0]["evidence_commands"][0]
    assert packet_a["autonomous_review"]["candidate"]["repository"] == (
        "loopx-project/loopx-verify-trees"
    )
    assert packet_a["autonomous_review"]["candidate"]["todo_preview"][
        "target_key"
    ] == f"github-pr-review:loopx-project/loopx-verify-trees#1@{'2' * 40}"
    assert len(packet_a["autonomous_review"]["items"]) == 2

    # review-b: forward ordering across both repos (older repo1 PR #1 first).
    assert (
        main(
            [
                *common,
                "pr-review",
                "--goal-id",
                "dual",
                "--agent-id",
                "review-b",
            ]
        )
        == 0
    )
    packet_b = json.loads(capsys.readouterr().out)
    assert [row["repository"] for row in packet_b["review_sequence"]] == [
        "loopx-project/loopx",
        "loopx-project/loopx-verify-trees",
    ]

    # Same-number collision observation advances cleanly when repo2 PR #1 is handled.
    ack = build_pull_request_review_queue_observation(
        repository=packet_a["request"]["repository"],
        pull_requests=packet_a["pull_requests"],
        result_completeness=packet_a["result_completeness"],
        previous_observation=packet_a["autonomous_review"],
        handled_exact_heads=[f"1@{'2' * 40}"],
        review_order="reverse",
    )
    assert ack["candidate"]["repository"] == "loopx-project/loopx"
    assert ack["candidate"]["head_oid"] == "1" * 40

    # Explicit --repo overrides multi-repo configuration and keeps single-repo parity.
    scan_calls.clear()
    assert (
        main(
            [
                *common,
                "pr-review",
                "--goal-id",
                "dual",
                "--repo",
                "loopx-project/loopx",
            ]
        )
        == 0
    )
    explicit_repo_packet = json.loads(capsys.readouterr().out)
    assert scan_calls == ["loopx-project/loopx"]
    assert "repositories" not in explicit_repo_packet["request"]
    assert "repository" not in explicit_repo_packet["pull_requests"][0]
    assert "repository" not in explicit_repo_packet["pull_requests"][0]["review_plan"]["target"]

    # Default-off Goal without repositories keeps single-repo parity.
    scan_calls.clear()
    assert main([*common, "pr-review", "--goal-id", "single"]) == 0
    single_packet = json.loads(capsys.readouterr().out)
    assert scan_calls == ["loopx-project/loopx"]
    assert "repositories" not in single_packet["request"]
    assert "repository" not in single_packet["pull_requests"][0]


def test_multirepo_target_exact_head_and_merge_readiness_resolution(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)
    monkeypatch.delenv(PRIVATE_VERIFY_TREES_MOUNT_ENV, raising=False)
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "common_runtime_root": str(tmp_path / "runtime"),
                "goals": [
                    {
                        "id": "dual",
                        "repo": str(tmp_path),
                        "coordination": {
                            "registered_agents": ["review-a", "review-b"]
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    common = [
        "--registry",
        str(registry),
        "--runtime-root",
        str(tmp_path / "runtime"),
        "--format",
        "json",
    ]
    assert (
        main(
            [
                *common,
                "configure-goal",
                "--goal-id",
                "dual",
                "--no-pr-review-wait-for-ci",
                "--pr-review-repo",
                "loopx-project/loopx",
                "--pr-review-repo",
                "loopx-project/loopx-verify-trees",
                "--execute",
            ]
        )
        == 0
    )
    capsys.readouterr()

    fixtures = runpy.run_path(
        str(Path(__file__).parents[1] / "test_pr_review_github_scan.py")
    )
    vt_pr = fixtures["_merge_ready_pr"]()
    vt_pr["number"] = 17
    vt_pr["headRefOid"] = "d" * 40
    vt_pr["url"] = "https://github.com/loopx-project/loopx-verify-trees/pull/17"
    if vt_pr.get("reviews"):
        vt_pr["reviews"][0]["commit"] = {"oid": "d" * 40}
        if isinstance(vt_pr["reviews"][0].get("body"), str):
            vt_pr["reviews"][0]["body"] = vt_pr["reviews"][0]["body"].replace(
                "a" * 40, "d" * 40
            )

    def fake_target_scan(*, repository: str, exact_heads, **kwargs):
        del kwargs
        if repository == "loopx-project/loopx-verify-trees" and list(exact_heads) == [
            f"17@{'d' * 40}"
        ]:
            return {
                "schema_version": "pr_review_source_scan_v0",
                "complete": True,
                "mode": "exact_targets",
                "pull_requests": [dict(vt_pr)],
                "states": [],
            }
        raise ValueError("not in this repo")

    def fake_fetch_pr(*, repo: str, number: int, **kwargs):
        del kwargs
        if repo == "loopx-project/loopx-verify-trees" and number == 17:
            return dict(vt_pr)
        raise RuntimeError("not found")

    monkeypatch.setattr(
        pr_review_cli_module, "scan_github_pull_request_targets", fake_target_scan
    )
    monkeypatch.setattr(pr_review_cli_module, "fetch_github_pull_request", fake_fetch_pr)
    monkeypatch.setattr(
        pr_review_cli_module,
        "fetch_github_review_thread_summary",
        lambda *, repo, number: {
            "schema_version": "github_review_thread_summary_v0",
            "complete": True,
            "total_count": 0,
            "unresolved_count": 0,
        },
    )
    monkeypatch.setattr(
        pr_review_cli_module, "resolve_current_github_login", lambda: "reviewer"
    )

    assert (
        main(
            [
                *common,
                "pr-review",
                "--goal-id",
                "dual",
                "--target-exact-head",
                f"17@{'d' * 40}",
            ]
        )
        == 0
    )
    target_packet = json.loads(capsys.readouterr().out)
    assert target_packet["pull_requests"][0]["repository"] == (
        "loopx-project/loopx-verify-trees"
    )
    assert target_packet["pull_requests"][0]["review_plan"]["target"][
        "repository"
    ] == "loopx-project/loopx-verify-trees"

    assert (
        main(
            [
                *common,
                "pr-review",
                "--goal-id",
                "dual",
                "--check-merge-readiness",
                f"17@{'d' * 40}",
            ]
        )
        == 0
    )
    readiness = json.loads(capsys.readouterr().out)
    assert readiness["ready"] is True
    assert readiness["repository"] == "loopx-project/loopx-verify-trees"


def test_private_verify_tree_mount_unmounted_and_synthetic_mounted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(PRIVATE_VERIFY_TREES_MOUNT_ENV, raising=False)
    unmounted = resolve_private_verify_tree_mount()
    assert unmounted == {
        "schema_version": "private_verify_tree_mount_v0",
        "status": "skipped_unmounted_public_contributor",
        "mount_env_var": PRIVATE_VERIFY_TREES_MOUNT_ENV,
        "public_redaction_required": True,
    }
    plan_unmounted = build_review_plan(
        {
            "number": 10,
            "head_oid": "a" * 40,
            "areas": {"product_runtime": 1},
            "review_action_kind": "review_pull_request_exact_head",
        }
    )
    assert plan_unmounted["private_verify_tree_mount"] == unmounted

    missing_dir = tmp_path / "does_not_exist"
    monkeypatch.setenv(PRIVATE_VERIFY_TREES_MOUNT_ENV, str(missing_dir))
    unavailable = resolve_private_verify_tree_mount()
    assert unavailable["status"] == "unavailable_unmounted"
    assert str(missing_dir) not in json.dumps(unavailable)

    mount_dir = tmp_path / "vt_mount"
    (mount_dir / "packs" / "synthetic_pack").mkdir(parents=True)
    monkeypatch.setenv(PRIVATE_VERIFY_TREES_MOUNT_ENV, str(mount_dir))
    mounted = resolve_private_verify_tree_mount()
    assert mounted == {
        "schema_version": "private_verify_tree_mount_v0",
        "status": "mounted_available",
        "mount_env_var": PRIVATE_VERIFY_TREES_MOUNT_ENV,
        "pack_count": 1,
        "public_redaction_required": True,
    }
    plan_mounted = build_review_plan(
        {
            "number": 10,
            "head_oid": "a" * 40,
            "areas": {"product_runtime": 1},
            "review_action_kind": "review_pull_request_exact_head",
        }
    )
    assert plan_mounted["private_verify_tree_mount"] == mounted
    assert str(tmp_path) not in json.dumps(plan_mounted)
    assert "synthetic_pack" not in json.dumps(plan_mounted)


def test_public_redaction_guard_rejects_leaks_fail_closed() -> None:
    fixtures = runpy.run_path(
        str(Path(__file__).parent / "test_pr_review_result_check.py")
    )
    packet, result = fixtures["_review"]()

    # Clean public URL + generalized invariant wording + env var name passes.
    result["review_body"] += (
        "\n\nGeneralized public contract invariant: missing mount env "
        "`LOOPX_PRIVATE_VERIFY_TREES_DIR` stays skipped; see "
        "https://github.com/loopx-project/loopx-verify-trees/pull/1.\n"
    )
    clean = check_review_result(packet, result)
    assert clean["ok"] is True
    assert clean["approval_consistent"] is True

    # Leak cases fail closed for both APPROVE and REQUEST_CHANGES.
    leak_samples = [
        ("local path", "\nSee " + "/Users" + "/example/private-vt/packs/case.py\n", "review_body:public_redaction_local_path"),
        ("home tilde path", "\nSee ~/private-vt/case.json\n", "review_body:public_redaction_local_path"),
        ("private pack suite path", "\nFailed suite loopx-verify-trees/packs/internal_suite/case_1.py\n", "review_body:public_redaction_private_verify_tree_pack_path"),
        ("held-out marker", "\nFails held_out_case repro check.\n", "review_body:public_redaction_private_verify_tree_marker"),
        ("env assignment", "\nLOOPX_PRIVATE_VERIFY_TREES_DIR=/opt/vt-packs\n", "review_body:public_redaction_private_verify_tree_marker"),
        ("fenced leak", "\n```text\nloopx-verify-trees/packs/hidden/test_case.py\n```\n", "review_body:public_redaction_private_verify_tree_pack_path"),
        ("comment leak", "\n<!-- held_out_fixture #9 -->\n", "review_body:public_redaction_private_verify_tree_marker"),
    ]
    for label, leak_text, expected_error in leak_samples:
        bad = json.loads(json.dumps(result))
        bad["review_body"] += leak_text
        checked = check_review_result(packet, bad)
        assert checked["ok"] is False, label
        assert checked["approval_consistent"] is False, label
        assert expected_error in checked["errors"], (label, checked["errors"])
        assert "public_redaction_remediation" in checked, label

    # REQUEST_CHANGES with a leaked private path also fails closed (ok=False).
    req_changes = json.loads(json.dumps(result))
    req_changes["verdict"] = "REQUEST_CHANGES"
    req_changes["evidence"]["problem_context"]["verdict"] = "off_goal"
    req_changes["review_body"] = (
        req_changes["review_body"].replace("English verdict: APPROVE", "English verdict: REQUEST_CHANGES")
        + "\nSee loopx-verify-trees/packs/internal_suite/case_2.py\n"
    )
    checked_rc = check_review_result(packet, req_changes)
    assert checked_rc["ok"] is False
    assert checked_rc["approval_consistent"] is False
    assert "review_body:public_redaction_private_verify_tree_pack_path" in checked_rc["errors"]

    assert public_redaction_errors("https://github.com/loopx-project/loopx-verify-trees/pull/1") == []
