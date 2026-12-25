from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

from loopx.capabilities.pr_review_queue.approval_closeout import (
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
