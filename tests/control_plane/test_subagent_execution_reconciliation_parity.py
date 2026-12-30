from __future__ import annotations

import pytest

from loopx.control_plane import effect_runtime
from loopx.control_plane.turn_driver import (
    subagent_execution_reconciliation as mod,
)


def _sample_receipt(**overrides: object) -> dict[str, object]:
    base: dict[str, object] = {
        "schema_version": "subagent_host_execution_receipt_v0",
        "bundle_id": "bundle_1234567890abcdef",
        "lane_id": "lane_1234567890abcdef",
        "goal_id": "goal-demo",
        "todo_id": "todo_alpha123",
        "execution_kind": "ephemeral_child",
        "runtime_id": "codex",
        "worker_ref": "worker-1",
        "source_state_ref": "state:v1",
        "task_packet_digest": "sha256:abcdef0123456789",
        "context_mode": "fresh",
        "workspace_ref": "worktree:lane-1",
        "status": "completed",
        "effect_classes": ["local_read"],
        "evidence_refs": ["ev:1"],
        "raw_transcript_copied": False,
    }
    base.update(overrides)
    return base


def test_empty_inputs_short_circuit_with_zero_rpcs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _fail(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("should not call TS runtime")

    monkeypatch.setattr(mod, "effect_runtime_projection_result", _fail)

    assert mod.normalize_subagent_host_execution_receipts(None) == []
    assert mod.reconcile_subagent_execution(None, []) is None


def test_reconcile_uses_compact_wire_and_validates_public_safety(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[dict[str, object]] = []
    real_fn = effect_runtime.effect_runtime_projection_result

    def _capture(method: str, params: dict[str, object]) -> dict[str, object]:
        captured.append({"method": method, "params": params})
        return dict(real_fn(method, params))

    monkeypatch.setattr(mod, "effect_runtime_projection_result", _capture)

    receipts = mod.normalize_subagent_host_execution_receipts([_sample_receipt()])
    assert len(receipts) == 1

    topology: dict[str, object] = {
        "bundle_id": "bundle_1234567890abcdef",
        "goal_id": "goal-demo",
        "source_state_ref": "state:v1",
        "oversized_unused": "z" * 2048,
        "lanes": [
            {
                "lane_id": "lane_1234567890abcdef",
                "todo_id": "todo_alpha123",
                "execution_kind": "ephemeral_child",
                "task_packet_digest": "sha256:abcdef0123456789",
                "allowed_effect_classes": ["local_read"],
                "workspace_requirement": "independent_git_worktree",
                "workspace_ref": "worktree:lane-1",
                "task_packet": {
                    "context": {"mode": "fresh", "unused_huge": "y" * 2048},
                    "guard": {"fallback_actions": ["retry_fresh"]},
                },
            }
        ],
    }
    rec = mod.reconcile_subagent_execution(topology, receipts)
    assert rec is not None
    assert rec["status"] == "reconciled"
    assert len(captured) == 2
    assert "oversized_unused" not in str(captured[1]["params"])
    assert "unused_huge" not in str(captured[1]["params"])

    with pytest.raises(ValueError):
        mod.normalize_subagent_host_execution_receipts(
            [_sample_receipt(workspace_ref="/Users/alice/private")]
        )
