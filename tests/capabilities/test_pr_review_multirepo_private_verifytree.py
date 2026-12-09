from __future__ import annotations

import json
import runpy
import subprocess
from pathlib import Path

import pytest

import loopx.capabilities.pr_review_queue.github_source as github_source_module
import loopx.cli_commands.pr_review as pr_review_cli_module
import loopx.pr_review_merge_readiness as merge_readiness_module
from loopx.capabilities.pr_review_queue.github_source import (
    GitHubPullRequestHeadMismatchError,
    GitHubPullRequestNotFoundError,
)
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

    # review-a: reverse ordering preserves strict repository priority tier
    # (tier 0 loopx-project/loopx before tier 1 loopx-project/loopx-verify-trees).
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
        "loopx-project/loopx",
        "loopx-project/loopx-verify-trees",
    ]
    assert packet_a["pull_requests"][0]["review_plan"]["target"]["repository"] == (
        "loopx-project/loopx"
    )
    assert packet_a["pull_requests"][0]["review_plan"]["result_template"][
        "target_repository"
    ] == "loopx-project/loopx"
    assert "--repo loopx-project/loopx" in packet_a["pull_requests"][0]["evidence_commands"][0]
    assert packet_a["pull_requests"][1]["review_plan"]["target"]["repository"] == (
        "loopx-project/loopx-verify-trees"
    )
    assert "--repo loopx-project/loopx-verify-trees" in packet_a["pull_requests"][1]["evidence_commands"][0]
    assert packet_a["autonomous_review"]["candidate"]["repository"] == (
        "loopx-project/loopx"
    )
    assert packet_a["autonomous_review"]["candidate"]["todo_preview"][
        "target_key"
    ] == f"github-pr-review:loopx-project/loopx#1@{'1' * 40}"
    assert len(packet_a["autonomous_review"]["items"]) == 2

    # review-b: forward ordering across both repos (tier 0 repo1 PR #1 first).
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

    # Same-number collision observation advances cleanly when tier 0 repo1 PR #1 is handled.
    ack = build_pull_request_review_queue_observation(
        repository=packet_a["request"]["repository"],
        pull_requests=packet_a["pull_requests"],
        result_completeness=packet_a["result_completeness"],
        previous_observation=packet_a["autonomous_review"],
        handled_exact_heads=[f"1@{'1' * 40}"],
        review_order="reverse",
        repositories=packet_a["request"]["repositories"],
    )
    assert ack["candidate"]["repository"] == "loopx-project/loopx-verify-trees"
    assert ack["candidate"]["head_oid"] == "2" * 40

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
        raise GitHubPullRequestNotFoundError(repository=repository, number=17)

    def fake_fetch_pr(*, repo: str, number: int, **kwargs):
        del kwargs
        if repo == "loopx-project/loopx-verify-trees" and number == 17:
            return dict(vt_pr)
        raise GitHubPullRequestNotFoundError(repository=repo, number=number)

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


def test_multirepo_target_exact_head_and_merge_readiness_fail_closed_on_repo_read_failure(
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
    target_head = f"17@{'d' * 40}"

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

    # 1. Multi-repo --target-exact-head: Repo A matches, Repo B times out -> fail closed!
    repo_b_behavior: dict[str, str] = {"mode": "timeout"}
    target_calls: list[str] = []

    def fake_target_scan(*, repository: str, exact_heads, **kwargs):
        del kwargs
        target_calls.append(repository)
        if repository == "loopx-project/loopx-verify-trees" and list(exact_heads) == [target_head]:
            return {
                "schema_version": "pr_review_source_scan_v0",
                "complete": True,
                "mode": "exact_targets",
                "pull_requests": [dict(vt_pr)],
                "states": [
                    {
                        "state": "exact_targets",
                        "fetch_limit": 1,
                        "fetched_count": 1,
                        "included_after_window": 1,
                        "detail_read_failures": 0,
                        "source_saturated": False,
                        "source_read_valid": True,
                    }
                ],
            }
        mode = repo_b_behavior["mode"]
        if mode == "timeout":
            raise subprocess.TimeoutExpired(cmd=["gh", "pr", "view"], timeout=30)
        if mode == "incomplete_scan":
            return {
                "schema_version": "pr_review_source_scan_v0",
                "complete": False,
                "mode": "exact_targets",
                "pull_requests": [],
                "states": [
                    {
                        "state": "exact_targets",
                        "fetch_limit": 1,
                        "fetched_count": 0,
                        "included_after_window": 0,
                        "detail_read_failures": 1,
                        "source_saturated": False,
                        "source_read_valid": False,
                    }
                ],
            }
        if mode == "head_mismatch":
            raise GitHubPullRequestHeadMismatchError(
                repository=repository,
                number=17,
                expected_head="d" * 40,
                actual_head="a" * 40,
            )
        raise GitHubPullRequestNotFoundError(repository=repository, number=17)

    monkeypatch.setattr(
        pr_review_cli_module, "scan_github_pull_request_targets", fake_target_scan
    )

    rc = main(
        [*common, "pr-review", "--goal-id", "dual", "--target-exact-head", target_head]
    )
    timeout_target_payload = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert timeout_target_payload["ok"] is False
    assert timeout_target_payload["result_completeness"]["complete"] is False
    assert timeout_target_payload["result_completeness"]["detail_read_failures"] == 1
    assert timeout_target_payload["result_completeness"]["source_scan"]["complete"] is False
    assert timeout_target_payload["result_completeness"]["source_scan"]["failed_repositories"] == [
        "loopx-project/loopx"
    ]
    assert "loopx-project/loopx" in timeout_target_payload["error"]
    assert "--repo OWNER/REPO" in timeout_target_payload["error"]
    assert "pull_requests" not in timeout_target_payload

    # Incomplete scan return (complete=False / detail_read_failures=1) also fails closed.
    repo_b_behavior["mode"] = "incomplete_scan"
    rc = main(
        [*common, "pr-review", "--goal-id", "dual", "--target-exact-head", target_head]
    )
    incomplete_target_payload = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert incomplete_target_payload["ok"] is False
    assert incomplete_target_payload["result_completeness"]["complete"] is False
    assert incomplete_target_payload["result_completeness"]["detail_read_failures"] == 1

    # Explicit --repo bypasses the unhealthy sibling repo and succeeds cleanly.
    repo_b_behavior["mode"] = "timeout"
    target_calls.clear()
    rc = main(
        [
            *common,
            "pr-review",
            "--goal-id",
            "dual",
            "--repo",
            "loopx-project/loopx-verify-trees",
            "--target-exact-head",
            target_head,
        ]
    )
    explicit_target_payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert target_calls == ["loopx-project/loopx-verify-trees"]
    assert explicit_target_payload["ok"] is True
    assert explicit_target_payload["result_completeness"]["complete"] is True
    assert explicit_target_payload["pull_requests"][0]["number"] == 17

    # Verified head mismatch in Repo B (different commit on same PR number) succeeds cleanly.
    repo_b_behavior["mode"] = "head_mismatch"
    rc = main(
        [*common, "pr-review", "--goal-id", "dual", "--target-exact-head", target_head]
    )
    mismatch_target_payload = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert mismatch_target_payload["ok"] is True
    assert mismatch_target_payload["result_completeness"]["complete"] is True
    assert (
        mismatch_target_payload["pull_requests"][0]["repository"]
        == "loopx-project/loopx-verify-trees"
    )

    # 2. Multi-repo --check-merge-readiness through real fetch_github_pull_request classification:
    gh_mode: dict[str, str] = {"loopx": "timeout"}
    gh_repos_called: list[str] = []

    def fake_run_gh_json(args: list[str], *, cwd: Path | None = None):
        del cwd
        if args[:1] == ["api"] and len(args) > 1 and "contents/.loopx/pr-review-profile.json" in args[1]:
            raise RuntimeError("HTTP 404: Not Found")
        repo = args[args.index("--repo") + 1]
        gh_repos_called.append(repo)
        if repo == "loopx-project/loopx-verify-trees":
            return dict(vt_pr)
        mode = gh_mode["loopx"]
        if mode == "timeout":
            raise subprocess.TimeoutExpired(cmd=["gh", *args], timeout=30)
        if mode == "repo_not_found":
            raise subprocess.CalledProcessError(
                1,
                ["gh", *args],
                stderr="GraphQL: Could not resolve to a Repository with the name 'loopx-project/loopx'. (repository)",
            )
        if mode == "pr_not_found":
            raise subprocess.CalledProcessError(
                1,
                ["gh", *args],
                stderr="GraphQL: Could not resolve to a PullRequest with the number of 17. (repository.pullRequest)",
            )
        raise RuntimeError(f"unexpected mode {mode}")

    monkeypatch.setattr(merge_readiness_module, "_run_gh_json", fake_run_gh_json)

    # Repo A ready + Repo B timeout -> MUST fail closed (ready=False, rc=1).
    rc = main(
        [*common, "pr-review", "--goal-id", "dual", "--check-merge-readiness", target_head]
    )
    timeout_readiness = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert timeout_readiness["ok"] is False
    assert timeout_readiness["ready"] is False
    assert timeout_readiness["failed_repositories"] == ["loopx-project/loopx"]
    assert "loopx-project/loopx" in timeout_readiness["error"]
    assert "--repo OWNER/REPO" in timeout_readiness["error"]

    # Repo A ready + Repo B missing/inaccessible repository -> MUST fail closed (never treated as PR 404).
    gh_mode["loopx"] = "repo_not_found"
    rc = main(
        [*common, "pr-review", "--goal-id", "dual", "--check-merge-readiness", target_head]
    )
    missing_repo_readiness = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert missing_repo_readiness["ok"] is False
    assert missing_repo_readiness["ready"] is False
    assert missing_repo_readiness["failed_repositories"] == ["loopx-project/loopx"]

    # Repo A ready + Repo B genuine PullRequest 404/NOT_FOUND -> succeeds cleanly!
    gh_mode["loopx"] = "pr_not_found"
    rc = main(
        [*common, "pr-review", "--goal-id", "dual", "--check-merge-readiness", target_head]
    )
    pr_not_found_readiness = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert pr_not_found_readiness["ok"] is True
    assert pr_not_found_readiness["ready"] is True
    assert pr_not_found_readiness["repository"] == "loopx-project/loopx-verify-trees"

    # Explicit --repo succeeds cleanly even while the sibling repo times out.
    gh_mode["loopx"] = "timeout"
    gh_repos_called.clear()
    rc = main(
        [
            *common,
            "pr-review",
            "--goal-id",
            "dual",
            "--repo",
            "loopx-project/loopx-verify-trees",
            "--check-merge-readiness",
            target_head,
        ]
    )
    explicit_readiness = json.loads(capsys.readouterr().out)
    assert rc == 0
    assert gh_repos_called == ["loopx-project/loopx-verify-trees"]
    assert explicit_readiness["ok"] is True
    assert explicit_readiness["ready"] is True
    assert explicit_readiness["repository"] == "loopx-project/loopx-verify-trees"

    # Provider-level target scan converts genuine PR-not-found to GitHubPullRequestNotFoundError,
    # while keeping missing-repo and timeout as non-not-found RuntimeError.
    with pytest.raises(GitHubPullRequestNotFoundError):
        github_source_module.scan_github_pull_request_targets(
            repository="loopx-project/loopx",
            exact_heads=[target_head],
            run_gh_json=lambda args, cwd=None: (_ for _ in ()).throw(
                subprocess.CalledProcessError(
                    1,
                    ["gh", *args],
                    stderr="GraphQL: Could not resolve to a PullRequest with the number of 17. (repository.pullRequest)",
                )
            ),
        )
    with pytest.raises(RuntimeError) as missing_repo_exc:
        github_source_module.scan_github_pull_request_targets(
            repository="loopx-project/loopx",
            exact_heads=[target_head],
            run_gh_json=lambda args, cwd=None: (_ for _ in ()).throw(
                subprocess.CalledProcessError(
                    1,
                    ["gh", *args],
                    stderr="GraphQL: Could not resolve to a Repository with the name 'loopx-project/loopx'. (repository)",
                )
            ),
        )
    assert not isinstance(missing_repo_exc.value, GitHubPullRequestNotFoundError)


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


def test_multirepo_strict_repository_tier_priority_forward_reverse_limit_and_parity() -> None:
    from loopx.pr_review import build_pr_review_packet

    vt_repo = "loopx-project/loopx-verify-trees"
    core_repo = "loopx-project/loopx"

    def _repo_pr(
        repo: str,
        number: int,
        *,
        author: str,
        ready_at: str,
        head_char: str,
        is_draft: bool = False,
    ) -> dict:
        row = _base_pr(number, author=author, ready_at=ready_at, head_char=head_char)
        row["repository"] = repo
        row["url"] = f"https://github.com/{repo}/pull/{number}"
        row["isDraft"] = is_draft
        return row

    # Private verify-trees PRs are owner-authored (lower single-repo forward tier)
    # while public core PRs include external contributors and newer timestamps.
    vt_old = _repo_pr(vt_repo, 11, author="reviewer", ready_at="2026-09-01T01:00:00Z", head_char="1")
    vt_new = _repo_pr(vt_repo, 12, author="reviewer", ready_at="2026-09-02T01:00:00Z", head_char="2")
    vt_draft = _repo_pr(vt_repo, 13, author="other", ready_at="2026-09-01T00:00:00Z", head_char="3", is_draft=True)

    core_ext_old = _repo_pr(core_repo, 101, author="external-a", ready_at="2026-09-01T00:00:00Z", head_char="a")
    core_ext_new = _repo_pr(core_repo, 102, author="external-b", ready_at="2026-09-03T00:00:00Z", head_char="b")
    core_owner_new = _repo_pr(core_repo, 103, author="reviewer", ready_at="2026-09-04T00:00:00Z", head_char="c")
    core_draft = _repo_pr(core_repo, 104, author="external-c", ready_at="2026-09-01T00:00:00Z", head_char="d", is_draft=True)

    all_prs = [core_ext_old, core_ext_new, core_owner_new, core_draft, vt_old, vt_new, vt_draft]
    private_first = [vt_repo, core_repo]
    public_first = [core_repo, vt_repo]

    # 1. Forward with private first: private PRs strictly precede public PRs
    #    (even though public PRs are from external contributors), forward within each repo.
    pkt_fwd = build_pr_review_packet(
        pull_requests=all_prs,
        repository=", ".join(private_first),
        repositories=private_first,
        reviewer_login="reviewer",
        review_order="forward",
        source="fixture",
        limit=100,
    )
    assert [(row["repository"], row["number"]) for row in pkt_fwd["review_sequence"]] == [
        (vt_repo, 11),
        (vt_repo, 12),
        (core_repo, 101),
        (core_repo, 102),
        (core_repo, 103),
    ]
    assert [(row["repository"], row["number"]) for row in pkt_fwd["pull_requests"]] == [
        (vt_repo, 11),
        (vt_repo, 12),
        (core_repo, 101),
        (core_repo, 102),
        (core_repo, 103),
        (vt_repo, 13),
        (core_repo, 104),
    ]
    assert pkt_fwd["scheduling_policy"]["repository_priority_order"] == private_first

    # 2. Reverse with private first: private PRs STILL strictly precede public PRs,
    #    while order WITHIN each repo is reversed (never inverting tier 0 below tier 1).
    pkt_rev = build_pr_review_packet(
        pull_requests=all_prs,
        repository=", ".join(private_first),
        repositories=private_first,
        reviewer_login="reviewer",
        review_order="reverse",
        source="fixture",
        limit=100,
    )
    assert [(row["repository"], row["number"]) for row in pkt_rev["review_sequence"]] == [
        (vt_repo, 12),
        (vt_repo, 11),
        (core_repo, 103),
        (core_repo, 102),
        (core_repo, 101),
    ]
    # Inactive drafts stay after all actionable PRs, ordered by repo tier.
    assert [(row["repository"], row["number"]) for row in pkt_rev["pull_requests"][-2:]] == [
        (vt_repo, 13),
        (core_repo, 104),
    ]

    # 3. Tight --limit (limit=2 with 1 actionable private PR + 2 private drafts + 5 public PRs):
    #    the 1 private actionable PR is always first + 1 public actionable PR (drafts never crowd out).
    five_public = [
        _repo_pr(core_repo, 200 + i, author=f"ext-{i}", ready_at=f"2026-09-0{i + 1}T00:00:00Z", head_char=f"{i + 4}")
        for i in range(5)
    ]
    vt_draft_2 = _repo_pr(vt_repo, 14, author="other", ready_at="2026-09-01T02:00:00Z", head_char="9", is_draft=True)
    tight_prs = [*five_public, vt_old, vt_draft, vt_draft_2]
    for order, expected_public in [("forward", 200), ("reverse", 204)]:
        pkt_tight = build_pr_review_packet(
            pull_requests=tight_prs,
            repository=", ".join(private_first),
            repositories=private_first,
            reviewer_login="reviewer",
            review_order=order,
            source="fixture",
            limit=2,
        )
        assert [(row["repository"], row["number"]) for row in pkt_tight["review_sequence"]] == [
            (vt_repo, 11),
            (core_repo, expected_public),
        ]
        assert len(pkt_tight["pull_requests"]) == 2

    # 4. Reversing configured repositories flips which repo tier comes first under both orders.
    pkt_flipped_fwd = build_pr_review_packet(
        pull_requests=all_prs,
        repository=", ".join(public_first),
        repositories=public_first,
        reviewer_login="reviewer",
        review_order="forward",
        source="fixture",
        limit=100,
    )
    assert [(row["repository"], row["number"]) for row in pkt_flipped_fwd["review_sequence"]] == [
        (core_repo, 101),
        (core_repo, 102),
        (core_repo, 103),
        (vt_repo, 11),
        (vt_repo, 12),
    ]
    pkt_flipped_rev = build_pr_review_packet(
        pull_requests=all_prs,
        repository=", ".join(public_first),
        repositories=public_first,
        reviewer_login="reviewer",
        review_order="reverse",
        source="fixture",
        limit=100,
    )
    assert [(row["repository"], row["number"]) for row in pkt_flipped_rev["review_sequence"]] == [
        (core_repo, 103),
        (core_repo, 102),
        (core_repo, 101),
        (vt_repo, 12),
        (vt_repo, 11),
    ]

    # 5. Autonomous observation follows the same strict repository tier order and detects priority flips.
    obs_rev = build_pull_request_review_queue_observation(
        repository=", ".join(private_first),
        repositories=private_first,
        pull_requests=pkt_rev["pull_requests"],
        result_completeness=pkt_rev["result_completeness"],
        review_order="reverse",
    )
    assert obs_rev["candidate"]["repository"] == vt_repo
    assert obs_rev["candidate"]["number"] == 12
    obs_next = build_pull_request_review_queue_observation(
        repository=", ".join(private_first),
        repositories=private_first,
        pull_requests=pkt_rev["pull_requests"],
        result_completeness=pkt_rev["result_completeness"],
        previous_observation=obs_rev,
        handled_exact_heads=[f"12@{'2' * 40}"],
        review_order="reverse",
    )
    assert obs_next["candidate"]["repository"] == vt_repo
    assert obs_next["candidate"]["number"] == 11
    obs_flipped = build_pull_request_review_queue_observation(
        repository=", ".join(public_first),
        repositories=public_first,
        pull_requests=pkt_flipped_rev["pull_requests"],
        result_completeness=pkt_flipped_rev["result_completeness"],
        previous_observation=obs_rev,
        review_order="reverse",
    )
    assert obs_flipped["observation_state"] == "material_transition"
    assert obs_flipped["candidate"]["repository"] == core_repo
    assert obs_flipped["candidate"]["number"] == 103

    # 6. Single-repo and empty repositories preserve exact legacy forward & reverse ordering.
    single_prs = [core_ext_old, core_ext_new, core_owner_new, core_draft]
    for repos_arg in ((), [core_repo]):
        legacy_fwd = build_pr_review_packet(
            pull_requests=single_prs,
            repository=core_repo,
            repositories=repos_arg,
            reviewer_login="reviewer",
            review_order="forward",
            source="fixture",
            limit=100,
        )
        legacy_rev = build_pr_review_packet(
            pull_requests=single_prs,
            repository=core_repo,
            repositories=repos_arg,
            reviewer_login="reviewer",
            review_order="reverse",
            source="fixture",
            limit=100,
        )
        assert [row["number"] for row in legacy_fwd["review_sequence"]] == [101, 102, 103]
        assert [row["number"] for row in legacy_rev["review_sequence"]] == [103, 102, 101]
        assert "repository_priority_order" not in legacy_fwd["scheduling_policy"]
        assert "repository_priority_order" not in legacy_rev["scheduling_policy"]


def test_multirepo_reordering_preserves_observation_checkpoint_and_rejects_member_change(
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
                        "id": "dual-ckpt",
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
    checkpoint_file = tmp_path / "pr-review-monitor.json"
    common = [
        "--registry",
        str(registry),
        "--runtime-root",
        str(tmp_path / "runtime"),
        "--format",
        "json",
    ]
    repo_a = "loopx-project/loopx"
    repo_b = "loopx-project/loopx-verify-trees"
    repo_c = "loopx-project/loopx-extra"

    assert (
        main(
            [
                *common,
                "configure-goal",
                "--goal-id",
                "dual-ckpt",
                "--no-pr-review-wait-for-ci",
                "--pr-review-agent-order",
                "review-a=reverse",
                "--pr-review-repo",
                repo_a,
                "--pr-review-repo",
                repo_b,
                "--execute",
            ]
        )
        == 0
    )
    capsys.readouterr()

    pr_a1 = _base_pr(10, author="other", ready_at="2026-09-01T00:00:00Z", head_char="1")
    pr_a1["url"] = f"https://github.com/{repo_a}/pull/10"
    pr_a2 = _base_pr(11, author="other", ready_at="2026-09-02T00:00:00Z", head_char="2")
    pr_a2["url"] = f"https://github.com/{repo_a}/pull/11"
    pr_b1 = _base_pr(20, author="other", ready_at="2026-09-03T00:00:00Z", head_char="a")
    pr_b1["url"] = f"https://github.com/{repo_b}/pull/20"
    pr_b2 = _base_pr(21, author="other", ready_at="2026-09-04T00:00:00Z", head_char="b")
    pr_b2["url"] = f"https://github.com/{repo_b}/pull/21"
    pr_c1 = _base_pr(30, author="other", ready_at="2026-09-05T00:00:00Z", head_char="c")
    pr_c1["url"] = f"https://github.com/{repo_c}/pull/30"

    by_repo = {
        repo_a: [pr_a1, pr_a2],
        repo_b: [pr_b1, pr_b2],
        repo_c: [pr_c1],
    }

    def fake_scan_prs(*, repo: str | None, **kwargs):
        del kwargs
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
        pr_review_cli_module, "resolve_current_github_repository", lambda: repo_a
    )

    obs_cmd = [
        *common,
        "pr-review",
        "--goal-id",
        "dual-ckpt",
        "--agent-id",
        "review-a",
        "--autonomous-observation",
        "--observation-state-file",
        str(checkpoint_file),
    ]

    # Step 1: Initial observation with [repo_a, repo_b] under reverse picks repo_a#11.
    assert main(obs_cmd) == 0
    pkt1 = json.loads(capsys.readouterr().out)
    assert pkt1["autonomous_review"]["candidate"]["repository"] == repo_a
    assert pkt1["autonomous_review"]["candidate"]["number"] == 11

    # Step 2: Mark repo_a#11 handled -> candidate advances to repo_a#10.
    handled_a2 = f"11@{'2' * 40}"
    assert main([*obs_cmd, "--handled-exact-head", handled_a2]) == 0
    pkt2 = json.loads(capsys.readouterr().out)
    assert pkt2["autonomous_review"]["handled_exact_heads"] == [handled_a2]
    assert pkt2["autonomous_review"]["candidate"]["repository"] == repo_a
    assert pkt2["autonomous_review"]["candidate"]["number"] == 10

    # Step 3: Mark repo_a#10 projected -> candidate advances to repo_b#21.
    projected_a1 = f"10@{'1' * 40}"
    assert main([*obs_cmd, "--projected-exact-head", projected_a1]) == 0
    pkt3 = json.loads(capsys.readouterr().out)
    assert pkt3["autonomous_review"]["handled_exact_heads"] == [handled_a2]
    assert pkt3["autonomous_review"]["projected_candidate_exact_heads"] == [projected_a1]
    assert pkt3["autonomous_review"]["candidate"]["repository"] == repo_b
    assert pkt3["autonomous_review"]["candidate"]["number"] == 21

    # Step 4: Reorder the SAME two repositories via configure-goal: [repo_b, repo_a].
    assert (
        main(
            [
                *common,
                "configure-goal",
                "--goal-id",
                "dual-ckpt",
                "--pr-review-repo",
                repo_b,
                "--pr-review-repo",
                repo_a,
                "--execute",
            ]
        )
        == 0
    )
    capsys.readouterr()

    # Step 5: Re-run autonomous observation against the SAME checkpoint file.
    # Must succeed, detect material_transition from priority reorder, select repo_b first,
    # preserve both handled and projected cursors, avoid spurious changed PR diffs, and
    # persist the new repository order in the checkpoint file.
    assert main(obs_cmd) == 0
    pkt4 = json.loads(capsys.readouterr().out)
    obs4 = pkt4["autonomous_review"]
    assert obs4["observation_state"] == "material_transition"
    assert obs4["repository"] == f"{repo_b}, {repo_a}"
    assert obs4["candidate"]["repository"] == repo_b
    assert obs4["candidate"]["number"] == 21
    assert obs4["handled_exact_heads"] == [handled_a2]
    assert obs4["projected_candidate_exact_heads"] == [projected_a1]
    assert obs4["changed_pr_numbers"] == []
    assert obs4["removed_pr_numbers"] == []
    saved_ckpt = json.loads(checkpoint_file.read_text(encoding="utf-8"))
    assert saved_ckpt["repository"] == f"{repo_b}, {repo_a}"
    assert saved_ckpt["autonomous_review"]["handled_exact_heads"] == [handled_a2]
    assert saved_ckpt["autonomous_review"]["projected_candidate_exact_heads"] == [projected_a1]

    # Step 6: Steady-state rerun with reordered [repo_b, repo_a] is now observed_unchanged.
    assert main(obs_cmd) == 0
    pkt5 = json.loads(capsys.readouterr().out)
    assert pkt5["autonomous_review"]["observation_state"] == "observed_unchanged"
    assert pkt5["autonomous_review"]["handled_exact_heads"] == [handled_a2]
    assert pkt5["autonomous_review"]["projected_candidate_exact_heads"] == [projected_a1]

    # Step 7: Change repository member set to [repo_b, repo_c] -> MUST still fail closed
    # with repository mismatch and leave the checkpoint file untouched!
    assert (
        main(
            [
                *common,
                "configure-goal",
                "--goal-id",
                "dual-ckpt",
                "--pr-review-repo",
                repo_b,
                "--pr-review-repo",
                repo_c,
                "--execute",
            ]
        )
        == 0
    )
    capsys.readouterr()
    before_bytes = checkpoint_file.read_bytes()
    assert main(obs_cmd) == 1
    mismatch_pkt = json.loads(capsys.readouterr().out)
    assert mismatch_pkt["ok"] is False
    assert "observation state repository does not match" in mismatch_pkt["error"]
    assert checkpoint_file.read_bytes() == before_bytes
