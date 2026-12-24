from __future__ import annotations

from typing import Any

import pytest

from loopx.control_plane.runtime import run_compaction as rc
from loopx.control_plane.runtime.run_history import build_run_history
from loopx.status import compact_run


def _sample_run(index: int) -> dict[str, Any]:
    return {
        "generated_at": f"2026-12-24T10:00:{index:02d}+00:00",
        "classification": "validated_progress",
        "agent_id": "worker-1",
        "todo_id": f"todo_{index}",
        "unrelated_heavy_blob": {"payload": "x" * 4096},
        "vision_checkpoint": {
            "schema_version": "vision_checkpoint_v0",
            "required": True,
            "satisfied": False,
            "decision": "missing_required",
            "delivery_boundary": "semantic_closeout",
            "triggers": [{"kind": "material_delivery_outcome", "delivery_outcome": "outcome_progress"}],
            "required_resolution": ["write_vision_patch"],
            "acceptance_gaps": [{"kind": "vision_outcome_checkpoint_required", "reason_code": "final_outcome_checkpoint_incomplete"}],
        },
    }


def test_run_compaction_scope_batches_and_trims_wire_payload_with_exact_parity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runs = [_sample_run(i) for i in range(4)]
    expected = [compact_run(run) for run in runs]

    ipc_calls: list[tuple[str, dict[str, Any]]] = []
    orig_result = rc.effect_runtime_result

    def counting_result(operation: str, params: dict[str, Any], **kwargs: Any) -> Any:
        ipc_calls.append((operation, params))
        return orig_result(operation, params, **kwargs)

    monkeypatch.setattr(rc, "effect_runtime_result", counting_result)
    with rc.run_compaction_scope(runs):
        actual = [compact_run(run) for run in runs]

    assert actual == expected
    assert len(ipc_calls) == 1
    op, params = ipc_calls[0]
    assert op == rc.RUNTIME_RUN_COMPACTION_METHOD
    assert params["operation"] == "compact_run_fields_batch"
    assert len(params["items"]) == 4
    for item in params["items"]:
        assert set(item["run"].keys()) == {"vision_checkpoint"}


def test_build_run_history_deduplicates_overlapping_runs_with_isolated_copies() -> None:
    shared_run = _sample_run(1)
    second_run = _sample_run(2)
    calls: list[int] = []

    def spy_compact(run: dict[str, Any]) -> dict[str, Any]:
        calls.append(id(run))
        return compact_run(run)

    history = {
        "goal_count": 1,
        "run_count": 2,
        "goals": [
            {
                "id": "g1",
                "registry_member": False,
                "latest_status_run": shared_run,
                "latest_runs": [shared_run, second_run],
                "semantic_history": {
                    "runs": [shared_run],
                    "owner_correction_run": shared_run,
                },
            }
        ],
        "runs": [shared_run, second_run],
    }
    summary = build_run_history(
        history,
        latest_run=lambda goal: goal["latest_status_run"],
        goal_lifecycle_fields=lambda _g, _r: {"lifecycle_phase": "active", "lifecycle_flags": []},
        subagent_activity_for_goal=lambda _g: None,
        compact_run=spy_compact,
        quota_status=lambda _g: {},
    )
    assert len(calls) == 2
    goal_summary = summary["goals"][0]
    goal_summary["latest_status_run"]["todo_id"] = "mutated"
    assert goal_summary["latest_runs"][0]["todo_id"] == "todo_1"
    assert summary["recent_runs"][0]["todo_id"] == "todo_1"
