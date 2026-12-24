from __future__ import annotations

from typing import Any

import pytest

from loopx.control_plane.effect_runtime import EffectRuntimeRejected, effect_runtime_result
from loopx.control_plane.goals import goal_vision as gv
from loopx.control_plane.work_items import lifecycle as lc
from loopx.status import LIFECYCLE_PRIORITY, run_lifecycle_flags


def _sample_vision_packet(index: int) -> dict[str, Any]:
    return {
        "schema_version": "goal_vision_replan_contract_v0",
        "state": "vision_patch_proposed",
        "vision_patch": {
            "vision_summary": f"Summary {index}",
            "acceptance_summary": f"Acceptance {index}",
            "advancement_policy": "repeat_until_closed",
        },
        "todo_delta": [f"retain:todo_{index}"],
    }


def test_lifecycle_history_scope_batches_run_flags_with_exact_parity_and_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runs = [
        {"classification": "validated_progress", "project_map": None},
        {"classification": "read_only_project_map", "project_map": {"files": 1}},
        {"classification": "bounded_replan_progress", "project_map": None},
        {"classification": "custom_progress_alpha", "project_map": None},
    ]
    expected = [run_lifecycle_flags(run) for run in runs]

    ipc_calls: list[dict[str, Any]] = []
    orig_result = lc.effect_runtime_result

    def counting_result(operation: str, params: dict[str, Any], **kwargs: Any) -> Any:
        ipc_calls.append({"operation": operation, "params": params})
        return orig_result(operation, params, **kwargs)

    monkeypatch.setattr(lc, "effect_runtime_result", counting_result)
    with lc.lifecycle_history_scope(runs=runs):
        actual = [run_lifecycle_flags(run) for run in runs]
        actual_again = [run_lifecycle_flags(run) for run in runs]

    assert actual == expected
    assert actual_again == expected
    assert len(ipc_calls) == 1
    assert ipc_calls[0]["operation"] == lc.WORK_ITEM_LIFECYCLE_METHOD
    assert ipc_calls[0]["params"]["operation"] == "run_flags"
    assert len(ipc_calls[0]["params"]["items"]) == 4

    monkeypatch.setattr(lc, "effect_runtime_result", orig_result)
    with pytest.raises(EffectRuntimeRejected):
        effect_runtime_result(
            lc.WORK_ITEM_LIFECYCLE_METHOD,
            {
                "schema_version": lc.WORK_ITEM_LIFECYCLE_REQUEST_SCHEMA,
                "operation": "run_flags",
                "lifecycle_priority": list(LIFECYCLE_PRIORITY),
                "items": ["not-an-object"],
            },
        )
    with pytest.raises(EffectRuntimeRejected):
        effect_runtime_result(
            lc.WORK_ITEM_LIFECYCLE_METHOD,
            {
                "schema_version": lc.WORK_ITEM_LIFECYCLE_REQUEST_SCHEMA,
                "operation": "run_flags",
                "lifecycle_priority": list(LIFECYCLE_PRIORITY),
                "items": [{} for _ in range(513)],
            },
        )


def test_goal_vision_compaction_scope_batches_with_isolated_copies_and_fail_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    packets = [_sample_vision_packet(i) for i in range(4)]
    expected = [gv.compact_goal_vision_packet(pkt) for pkt in packets]

    ipc_calls: list[dict[str, Any]] = []
    orig_result = gv.effect_runtime_result

    def counting_result(operation: str, params: dict[str, Any], **kwargs: Any) -> Any:
        ipc_calls.append({"operation": operation, "params": params})
        return orig_result(operation, params, **kwargs)

    monkeypatch.setattr(gv, "effect_runtime_result", counting_result)
    with gv.goal_vision_compaction_scope([*packets, packets[0], None]):
        first_pass = [gv.compact_goal_vision_packet(pkt) for pkt in packets]
        assert first_pass[0] is not None
        first_pass[0]["state"] = "mutated"
        second_pass = gv.compact_goal_vision_packet(packets[0])

    assert first_pass[1:] == expected[1:]
    assert second_pass == expected[0]
    assert len(ipc_calls) == 1
    assert ipc_calls[0]["operation"] == gv.GOAL_VISION_PACKET_COMPACT_METHOD
    assert len(ipc_calls[0]["params"]["packets"]) == 4

    monkeypatch.setattr(gv, "effect_runtime_result", orig_result)
    with pytest.raises(EffectRuntimeRejected):
        effect_runtime_result(
            gv.GOAL_VISION_PACKET_COMPACT_METHOD,
            {
                "schema_version": gv.GOAL_VISION_PACKET_COMPACT_REQUEST_SCHEMA,
                "packets": [{} for _ in range(513)],
            },
        )
