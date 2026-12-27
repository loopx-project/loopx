from __future__ import annotations

import subprocess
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
