from __future__ import annotations

import pytest

from loopx.control_plane import effect_runtime
from loopx.control_plane.work_items import capability_monitor_fallback as mod


def test_short_circuits_non_skip_or_empty_monitors_with_zero_rpcs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _fail(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("should not invoke TS runtime")

    monkeypatch.setattr(mod, "effect_runtime_projection_result", _fail)

    assert mod.build_capability_skip_monitor_fallback_contract(None, {}) == (None, None)
    assert mod.build_capability_skip_monitor_fallback_contract(
        {"action": "allow"}, {"monitor_open_items": [{"todo_id": "todo_1"}]}
    ) == (None, None)
    assert mod.build_capability_skip_monitor_fallback_contract(
        {"action": "skip"}, {"monitor_open_items": []}
    ) == (None, None)


def test_compact_wire_and_all_three_fallback_modes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[dict[str, object]] = []
    real_fn = effect_runtime.effect_runtime_projection_result

    def _capture(method: str, params: dict[str, object]) -> dict[str, object]:
        captured.append({"method": method, "params": params})
        return dict(real_fn(method, params))

    monkeypatch.setattr(mod, "effect_runtime_projection_result", _capture)

    gate = {
        "action": "skip",
        "blocked_candidates": [
            {"task_class": "advancement_task", "oversized_blob": "x" * 2048},
        ],
    }
    due_summary = {
        "monitor_open_items": [{"todo_id": "todo_mon_1", "text": "watch PR"}],
        "monitor_due_count": 1,
        "monitor_due_items": [
            {
                "todo_id": "todo_mon_1",
                "next_due_at": "2026-12-30T00:00:00Z",
                "oversized_item_blob": "y" * 2048,
            }
        ],
    }
    contract, fallback = mod.build_capability_skip_monitor_fallback_contract(
        gate, due_summary
    )
    assert contract is not None and fallback is not None
    assert contract["obligation"] == "attempt_due_monitor"
    assert fallback["mode"] == "due_monitor_attempt"
    assert len(captured) == 1
    assert "oversized_blob" not in str(captured[0]["params"])
    assert "oversized_item_blob" not in str(captured[0]["params"])

    gap_summary = {
        "monitor_open_items": [{"todo_id": "todo_gap_1", "text": "watch PR"}],
        "monitor_schedule_gap_count": 1,
        "monitor_schedule_gap_items": [{"todo_id": "todo_gap_1"}],
    }
    gap_contract, gap_fallback = mod.build_capability_skip_monitor_fallback_contract(
        gate, gap_summary
    )
    assert gap_contract is not None and gap_fallback is not None
    assert gap_contract["obligation"] == "repair_monitor_schedule_metadata"
    assert gap_fallback["mode"] == "monitor_schedule_metadata_repair"

    quiet_summary = {
        "monitor_open_items": [{"todo_id": "todo_quiet_1", "text": "  watch PR  "}],
    }
    quiet_contract, quiet_fallback = mod.build_capability_skip_monitor_fallback_contract(
        gate, quiet_summary
    )
    assert quiet_contract is not None and quiet_fallback is not None
    assert quiet_contract["obligation"] == "quiet_until_material_monitor_transition"
    assert quiet_contract["must_attempt_work"] is False
    assert quiet_fallback["mode"] == "monitor_quiet_wait"
