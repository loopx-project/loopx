from __future__ import annotations

import json
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import patch

from loopx.canary.premerge import build_premerge_validation_gate
from loopx.capabilities.pr_review_queue.approval_closeout import (
    _normalize_git_diff_path,
    classify_risk_lane,
    evaluate_anti_entropy_shadow,
    evaluate_anti_entropy_shadow_for_git_diff,
)


def test_evaluate_anti_entropy_shadow_returns_observe_only_verdict() -> None:
    result = evaluate_anti_entropy_shadow(
        {
            "files": [
                {
                    "path": "lib/plain.py",
                    "previous_path": "loopx/control_plane/permission_policy.py",
                    "additions": 1,
                    "deletions": 1,
                }
            ]
        }
    )
    assert result["schema_version"] == "sdlc_anti_entropy_shadow_verdict_v0"
    assert result["mode"] == "observe"
    assert result["shadow"] is True
    assert result["blocking"] is False
    assert result["risk_lane"]["risk_lane"] == "slow_lane"
    assert result["risk_lane"]["changed_files"] == 1


def test_evaluate_anti_entropy_shadow_degrades_safely_on_error() -> None:
    with patch(
        "loopx.capabilities.pr_review_queue.approval_closeout.effect_runtime_result",
        side_effect=RuntimeError("runtime offline"),
    ):
        result = evaluate_anti_entropy_shadow(
            {"files": [{"path": "docs/note.md", "additions": 1, "deletions": 0}]}
        )
    assert result["schema_version"] == "sdlc_anti_entropy_shadow_verdict_v0"
    assert result["mode"] == "observe"
    assert result["blocking"] is False
    assert result["status"] == "unavailable"
    assert "runtime offline" in str(result["error"])


def test_classify_risk_lane_honors_previous_paths_on_rename() -> None:
    result = classify_risk_lane(
        {
            "changed_files": 1,
            "additions": 1,
            "deletions": 1,
            "paths": ["lib/plain.py"],
            "previous_paths": ["loopx/control_plane/permission_policy.py"],
        }
    )
    assert result["risk_lane"] == "slow_lane"
    assert result["touches_redline_surface"] is True
    assert result["changed_files"] == 1


def test_evaluate_anti_entropy_shadow_forces_observe_mode() -> None:
    captured: dict[str, Any] = {}

    def fake_runtime(method: str, payload: dict[str, Any]) -> dict[str, Any]:
        captured["method"] = method
        captured["payload"] = payload
        return {
            "schema_version": "sdlc_anti_entropy_shadow_verdict_v0",
            "mode": "observe",
            "shadow": True,
            "blocking": False,
            "verdict": "CLEAN",
        }

    with patch(
        "loopx.capabilities.pr_review_queue.approval_closeout.effect_runtime_result",
        side_effect=fake_runtime,
    ):
        result = evaluate_anti_entropy_shadow({"mode": "enforce", "files": []})

    assert captured["method"] == "capabilities.sdlc.anti_entropy.shadow_pilot.evaluate"
    assert captured["payload"]["mode"] == "observe"
    assert result["blocking"] is False


def test_git_diff_shadow_marks_unresolved_base_unavailable(tmp_path: Path) -> None:
    (tmp_path / ".git").mkdir()

    result = evaluate_anti_entropy_shadow_for_git_diff(
        ["docs/guide.md"],
        base_ref="origin/main",
        repo_root=tmp_path,
    )

    assert result is not None
    assert result["mode"] == "observe"
    assert result["blocking"] is False
    assert result["status"] == "unavailable"
    assert str(result["error"]).startswith("base_unresolved:")


def test_git_diff_shadow_in_valid_repo_never_falls_back_to_head(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_rename_repo(repo)
    (repo / "docs" / "note.md").write_text("doc line\ndoc extra\nuncommitted\n", encoding="utf-8")

    bad_base = evaluate_anti_entropy_shadow_for_git_diff(
        ["docs/note.md"],
        base_ref="origin/missing-base",
        repo_root=repo,
    )
    assert bad_base is not None
    assert bad_base["blocking"] is False
    assert bad_base["status"] == "unavailable"
    assert str(bad_base["error"]).startswith("base_unresolved:")

    outside = evaluate_anti_entropy_shadow_for_git_diff(
        ["docs/untracked-note.md"],
        base_ref="HEAD~1",
        repo_root=repo,
    )
    assert outside is not None
    assert outside["blocking"] is False
    assert outside["status"] == "unavailable"
    assert str(outside["error"]).startswith("diff_incomplete:")


def test_normalize_pr_marks_missing_file_inventory_shadow_unavailable() -> None:
    from datetime import datetime, timezone

    from loopx import pr_review

    with patch(
        "loopx.capabilities.pr_review_queue.approval_closeout.evaluate_anti_entropy_shadow",
        side_effect=AssertionError("incomplete inventory must not be evaluated"),
    ):
        item = pr_review._normalize_pr(
            {
                "number": 7,
                "title": "incomplete detail row",
                "state": "OPEN",
                "headRefOid": "a" * 40,
                "changedFiles": 3,
                "additions": 10,
                "deletions": 2,
            },
            reviewer_login="reviewer",
            generated_at=datetime.now(timezone.utc),
            fresh_audit_exact_heads=set(),
            wait_for_ci=False,
        )
    shadow = item["anti_entropy_shadow"]
    assert shadow["status"] == "unavailable"
    assert shadow["blocking"] is False
    assert shadow["error"] == "file_inventory_incomplete"


def _normalize_pr_shadow_case(
    files: Any,
    *,
    additions: int,
    deletions: int,
    number: int = 9,
) -> dict[str, Any]:
    from loopx import pr_review

    return pr_review._normalize_pr(
        {
            "number": number,
            "title": "Update library",
            "state": "OPEN",
            "headRefOid": "c" * 40,
            "changedFiles": 1,
            "additions": additions,
            "deletions": deletions,
            "files": files,
        },
        reviewer_login="reviewer",
        generated_at=datetime.now(timezone.utc),
        fresh_audit_exact_heads=set(),
        wait_for_ci=False,
    )


def test_normalize_pr_path_only_inventory_marks_shadow_unavailable_and_keeps_formal_lane() -> None:
    for files in (["lib/plain.py"], [{"path": "lib/plain.py"}]):
        with patch(
            "loopx.capabilities.pr_review_queue.approval_closeout.evaluate_anti_entropy_shadow",
            side_effect=AssertionError("path-only inventory must not be evaluated"),
        ):
            item = _normalize_pr_shadow_case(files, additions=600, deletions=0)
        assert item["risk_lane"]["risk_lane"] == "slow_lane"
        shadow = item["anti_entropy_shadow"]
        assert shadow["status"] == "unavailable"
        assert shadow["blocking"] is False
        assert shadow["error"] == "file_stats_incomplete"


def test_normalize_pr_shadow_matches_formal_lane_for_complete_stats_and_explicit_zeros() -> None:
    path_only = _normalize_pr_shadow_case(["lib/plain.py"], additions=600, deletions=0)
    complete = _normalize_pr_shadow_case(
        [{"path": "lib/plain.py", "additions": 600, "deletions": 0}],
        additions=600,
        deletions=0,
    )
    assert complete["risk_lane"] == path_only["risk_lane"]
    assert complete["risk_lane"]["risk_lane"] == "slow_lane"
    shadow = complete["anti_entropy_shadow"]
    assert shadow.get("status") != "unavailable"
    assert shadow["blocking"] is False
    assert shadow["risk_lane"]["risk_lane"] == "slow_lane"
    assert shadow["diff_scope"]["whole_pr"]["additions"] == 600
    assert shadow["diff_scope"]["whole_pr"]["deletions"] == 0

    zero_value = _normalize_pr_shadow_case(
        [{"path": "docs/note.md", "additions": 1, "deletions": 0}],
        additions=1,
        deletions=0,
    )
    assert zero_value["risk_lane"]["risk_lane"] == "fast_lane"
    zero_shadow = zero_value["anti_entropy_shadow"]
    assert zero_shadow.get("status") != "unavailable"
    assert zero_shadow["risk_lane"]["risk_lane"] == "fast_lane"
    assert zero_shadow["diff_scope"]["whole_pr"]["deletions"] == 0


def test_normalize_pr_inconsistent_file_stats_mark_shadow_unavailable() -> None:
    item = _normalize_pr_shadow_case(
        [{"path": "lib/plain.py", "additions": 1, "deletions": 0}],
        additions=600,
        deletions=0,
    )
    assert item["risk_lane"]["risk_lane"] == "slow_lane"
    shadow = item["anti_entropy_shadow"]
    assert shadow["status"] == "unavailable"
    assert shadow["blocking"] is False
    assert shadow["error"] == "file_stats_inconsistent_with_pr_totals"


def test_pr_review_fixture_compares_path_only_and_complete_inventory(
    tmp_path: Path, capsys: Any
) -> None:
    from loopx.cli import main as cli_main

    base = {
        "title": "Update library",
        "url": "https://github.com/owner/repo/pull/9",
        "author": {"login": "contributor"},
        "baseRefName": "main",
        "headRefName": "codex/update-library",
        "headRefOid": "c" * 40,
        "createdAt": "2026-12-30T00:00:00Z",
        "updatedAt": "2026-12-30T00:00:00Z",
        "isDraft": False,
        "reviewDecision": "REVIEW_REQUIRED",
        "mergeStateStatus": "CLEAN",
        "body": "Update library.",
        "changedFiles": 1,
        "additions": 600,
        "deletions": 0,
        "statusCheckRollup": [
            {"name": "build", "status": "COMPLETED", "conclusion": "SUCCESS"}
        ],
        "commits": [{"messageHeadline": "Update library"}],
    }
    fixture = tmp_path / "fixture.json"
    fixture.write_text(
        json.dumps(
            {
                "repository": "owner/repo",
                "pull_requests": [
                    {**base, "number": 901, "files": ["lib/plain.py"]},
                    {
                        **base,
                        "number": 902,
                        "files": [
                            {"path": "lib/plain.py", "additions": 600, "deletions": 0}
                        ],
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    assert cli_main(["--format", "json", "pr-review", "--fixture", str(fixture)]) == 0
    payload = json.loads(capsys.readouterr().out)
    by_number = {item["number"]: item for item in payload["pull_requests"]}
    path_only = by_number[901]
    complete = by_number[902]
    assert path_only["risk_lane"]["risk_lane"] == "slow_lane"
    assert path_only["risk_lane"] == complete["risk_lane"]
    assert path_only["anti_entropy_shadow"]["status"] == "unavailable"
    assert path_only["anti_entropy_shadow"]["blocking"] is False
    assert complete["anti_entropy_shadow"].get("status") != "unavailable"
    assert complete["anti_entropy_shadow"]["risk_lane"]["risk_lane"] == "slow_lane"


def test_normalize_pr_forwards_overlap_observation_status_to_shadow() -> None:
    from datetime import datetime, timezone

    from loopx import pr_review

    captured: dict[str, Any] = {}

    def fake_shadow(request: dict[str, Any]) -> dict[str, Any]:
        captured.update(request)
        return {
            "schema_version": "sdlc_anti_entropy_shadow_verdict_v0",
            "mode": "observe",
            "shadow": True,
            "blocking": False,
            "status": "unavailable",
        }

    with patch(
        "loopx.capabilities.pr_review_queue.approval_closeout.evaluate_anti_entropy_shadow",
        side_effect=fake_shadow,
    ):
        item = pr_review._normalize_pr(
            {
                "number": 8,
                "title": "exact target row",
                "state": "OPEN",
                "headRefOid": "b" * 40,
                "changedFiles": 1,
                "additions": 1,
                "deletions": 0,
                "files": [{"path": "docs/a.md", "additions": 1, "deletions": 0}],
            },
            reviewer_login="reviewer",
            generated_at=datetime.now(timezone.utc),
            fresh_audit_exact_heads=set(),
            wait_for_ci=False,
            overlap_observation_status="unobserved_target_query",
        )
    assert captured["overlap_observation_status"] == "unobserved_target_query"
    assert item["anti_entropy_shadow"]["blocking"] is False


def test_premerge_shadow_advisory_never_blocks_gate(tmp_path: Path) -> None:
    fake_shadow: dict[str, Any] = {
        "schema_version": "sdlc_anti_entropy_shadow_verdict_v0",
        "mode": "observe",
        "shadow": True,
        "blocking": False,
        "status": "unavailable",
        "error": "simulated failure",
    }
    with patch(
        "loopx.capabilities.pr_review_queue.approval_closeout.evaluate_anti_entropy_shadow",
        return_value=fake_shadow,
    ):
        advisory = evaluate_anti_entropy_shadow_for_git_diff(
            ["docs/guide.md"],
            base_ref="HEAD",
            repo_root=tmp_path,
        )
    assert advisory is not None
    assert advisory["blocking"] is False
    assert advisory["status"] == "unavailable"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )


def _init_rename_repo(repo: Path) -> None:
    repo.mkdir()
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "shadow-pilot@example.test")
    _git(repo, "config", "user.name", "Shadow Pilot")
    dot_dir = repo / ".config"
    dot_dir.mkdir(parents=True)
    (dot_dir / "permission_policy.py").write_text("rule one\nrule two\n")
    control_plane = repo / "loopx" / "control_plane"
    control_plane.mkdir(parents=True)
    (control_plane / "permission_policy.py").write_text("line one\nline two\nline three\n")
    docs = repo / "docs"
    docs.mkdir()
    (docs / "note.md").write_text("doc line\n")
    catalog = docs / "concepts" / "interaction-pattern-catalog.md"
    catalog.parent.mkdir(parents=True)
    catalog.write_text(
        (Path(__file__).resolve().parents[3] / "docs/concepts/interaction-pattern-catalog.md")
        .read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    (repo / "examples").mkdir()
    (repo / "examples" / "README.md").write_text("fixture\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "mv", "loopx/control_plane/permission_policy.py", "loopx/control_plane/plain.py")
    (control_plane / "plain.py").write_text("line one\nline two\nline three\nline four\n")
    (docs / "note.md").write_text("doc line\ndoc extra\n")
    _git(repo, "mv", ".config/permission_policy.py", ".config/plain.py")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "same-directory rename and docs")


def test_git_rename_keeps_previous_redline_path_and_additions(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_rename_repo(repo)
    changed_files = [
        "loopx/control_plane/plain.py",
        "docs/note.md",
        ".config/plain.py",
    ]

    shadow = evaluate_anti_entropy_shadow_for_git_diff(
        changed_files,
        base_ref="HEAD~1",
        repo_root=repo,
    )

    assert shadow is not None
    assert shadow["risk_lane"]["risk_lane"] == "slow_lane"
    assert shadow["risk_lane"]["touches_redline_surface"] is True
    assert shadow["risk_lane"]["redline_paths"] == [
        "loopx/control_plane/permission_policy.py",
        ".config/permission_policy.py",
    ]
    assert shadow["risk_lane"]["additions"] == 2


def test_premerge_gate_git_rename_reports_previous_redline_path_and_additions(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_rename_repo(repo)
    changed_files = [
        "loopx/control_plane/plain.py",
        "docs/note.md",
        ".config/plain.py",
    ]

    gate = build_premerge_validation_gate(
        repo_root=repo,
        changed_files=changed_files,
        base_ref="HEAD~1",
        execute=False,
        runtime_root=tmp_path / "runtime",
    )

    shadow = gate.get("anti_entropy_shadow")
    assert shadow is not None
    assert shadow["risk_lane"]["risk_lane"] == "slow_lane"
    assert shadow["risk_lane"]["touches_redline_surface"] is True
    assert shadow["risk_lane"]["redline_paths"] == [
        "loopx/control_plane/permission_policy.py",
        ".config/permission_policy.py",
    ]
    assert shadow["risk_lane"]["additions"] == 2


def test_normalize_git_diff_path_keeps_dot_directories() -> None:
    assert _normalize_git_diff_path("./.github/loopx-review-profile/rule.md") == (
        ".github/loopx-review-profile/rule.md"
    )
