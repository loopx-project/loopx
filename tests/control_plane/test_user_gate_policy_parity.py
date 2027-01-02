from __future__ import annotations

from typing import Any

import pytest

from loopx.control_plane import effect_runtime
from loopx.control_plane.todos import user_gate as mod
from loopx.status import active_state_todo_attention_item


def test_empty_summaries_short_circuit_without_runtime_rpc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    real_call = effect_runtime.effect_runtime_projection_result

    def spy_call(method: str, params: dict[str, Any]) -> Any:
        calls.append(method)
        return real_call(method, params)

    monkeypatch.setattr(mod, "effect_runtime_projection_result", spy_call)

    assert mod.open_user_gate_todo_items({}) == []
    assert mod.open_user_gate_todo_items({"open_count": 3, "items": []}) == []
    assert mod.has_open_user_gate_todo({}) is False
    assert (
        active_state_todo_attention_item(
            {"id": "goal-empty"},
            {"user_todos": {}, "agent_todos": {}},
            None,
        )
        is None
    )
    assert calls == []


def test_gate_open_items_without_open_count_still_surface_active_state_user_gate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    real_call = effect_runtime.effect_runtime_projection_result

    def spy_call(method: str, params: dict[str, Any]) -> Any:
        calls.append(method)
        return real_call(method, params)

    monkeypatch.setattr(mod, "effect_runtime_projection_result", spy_call)

    gate_only_summary = {
        "open_count": 0,
        "gate_open_items": [
            {
                "todo_id": "todo_gate01",
                "task_class": "user_gate",
                "text": "Approve production deploy",
                "done": False,
            }
        ],
    }
    items = mod.open_user_gate_todo_items(gate_only_summary)
    assert len(items) == 1
    assert items[0]["todo_id"] == "todo_gate01"
    assert calls == ["todo.user_gate.evaluate"]

    attention = active_state_todo_attention_item(
        {"id": "goal-gate-only"},
        {"user_todos": gate_only_summary, "agent_todos": {}},
        None,
    )
    assert attention is not None
    assert attention.get("status") == "active_state_user_gate"
