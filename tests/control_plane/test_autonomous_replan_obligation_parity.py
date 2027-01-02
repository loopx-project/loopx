from __future__ import annotations

import pytest

from loopx.control_plane import effect_runtime
from loopx.control_plane.work_items import autonomous_replan_obligation as obligation_mod


def test_build_autonomous_replan_obligation_uses_single_rpc_and_compact_wire(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[dict[str, object]] = []
    real_fn = effect_runtime.effect_runtime_projection_result

    def _capture(method: str, params: dict[str, object]) -> dict[str, object]:
        captured.append({"method": method, "params": params})
        return dict(real_fn(method, params))

    monkeypatch.setattr(obligation_mod, "effect_runtime_projection_result", _capture)

    obligation = obligation_mod.build_autonomous_replan_obligation(
        [
            {
                "kind": "dead_monitor_repeat",
                "monitor_target_id": "mon-9",
                "run_count": 5,
                "threshold": 5,
            }
        ],
        agent_todos={
            "first_open_items": [
                {
                    "text": "Investigate stuck monitor",
                    "priority": "P1",
                    "claimed_by": "worker-a",
                    "oversized_blob": "x" * 2048,
                }
            ],
            "unused_huge_list": ["y" * 2048],
        },
        public_safe_compact_text=lambda value, limit=140: str(value or "")[:limit],
        autonomous_replan_schema_version="autonomous_replan_obligation_v0",
        autonomous_replan_stall_threshold=2,
        dead_monitor_repeat_threshold=5,
        dead_monitor_repeat_schema_version="dead_monitor_repeat_v0",
    )

    assert obligation is not None
    assert obligation["agent_id"] == "worker-a"
    assert obligation["stall_threshold"] == 5
    assert isinstance(obligation["dead_monitor_detector"], dict)
    assert len(captured) == 1
    assert captured[0]["method"] == "work_item.autonomous_replan_obligation.evaluate"
    sent_params = captured[0]["params"]
    assert isinstance(sent_params, dict)
    assert "agent_todos" not in sent_params
    assert "unused_huge_list" not in str(sent_params)


def test_empty_run_history_helpers_short_circuit_with_zero_rpcs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _fail(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("should not call effect_runtime_projection_result")

    monkeypatch.setattr(obligation_mod, "effect_runtime_projection_result", _fail)

    assert (
        obligation_mod.run_history_monitor_wait_already_acknowledged(
            [{"classification": "progress"}],
            signal_count=1,
            autonomous_replan_ack_recorded=lambda _run: True,
            neutral_classifications=set(),
        )
        is False
    )
    assert (
        obligation_mod._external_review_agent_runs(
            [],
            neutral_classifications=set(),
            agent_id=None,
        )
        == []
    )


def test_external_review_agent_runs_sends_compact_wire_and_preserves_original_objects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[dict[str, object]] = []
    real_fn = effect_runtime.effect_runtime_projection_result

    def _capture(method: str, params: dict[str, object]) -> dict[str, object]:
        captured.append({"method": method, "params": params})
        return dict(real_fn(method, params))

    monkeypatch.setattr(obligation_mod, "effect_runtime_projection_result", _capture)

    run_a: dict[str, object] = {
        "agent_id": "agent-a",
        "classification": "progress",
        "huge_payload": "z" * 4096,
    }
    run_b: dict[str, object] = {
        "agent_id": "agent-b",
        "classification": "progress",
        "huge_payload": "w" * 4096,
    }
    selected = obligation_mod._external_review_agent_runs(
        [run_a, run_b],
        neutral_classifications=set(),
        agent_id=None,
    )

    assert selected == [run_a]
    assert selected[0] is run_a
    assert len(captured) == 1
    assert "huge_payload" not in str(captured[0]["params"])


def test_build_autonomous_replan_obligation_payload_rejects_non_bool_include_agent_id() -> None:
    with pytest.raises(effect_runtime.EffectRuntimeRejected):
        obligation_mod.build_autonomous_replan_obligation_payload(
            schema_version="autonomous_replan_obligation_v0",
            stall_threshold=2,
            trigger_count=1,
            triggers=[{"kind": "periodic_review_due"}],
            guidance_actions=["keep"],
            todo_actions=[],
            stop_condition="stop",
            recommended_action="replan",
            include_agent_id="false",  # type: ignore[arg-type]
        )
