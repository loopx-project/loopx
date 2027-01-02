from __future__ import annotations

from typing import Any

import pytest

from loopx.control_plane import effect_runtime
from loopx.control_plane.quota import recent_runs as mod


def test_empty_runs_short_circuit_and_oversized_excluded_blob_does_not_block(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    real_call = effect_runtime.effect_runtime_projection_result

    def spy_call(method: str, params: dict[str, Any]) -> Any:
        calls.append(method)
        return real_call(method, params)

    monkeypatch.setattr(mod, "effect_runtime_projection_result", spy_call)

    assert mod.consecutive_unchanged_monitor_observations({}, goal_id="g1") == []
    assert mod.agent_delivery_history([], "agent-a") == (None, [])
    assert mod.recent_external_monitor_observation_unchanged({}, goal_id="g1") is None
    assert mod.latest_unchanged_monitor_observation({}, goal_id="g1") is None
    assert calls == []

    # Oversized excluded blob on run must not hit request_too_large and uses 1 RPC
    payload = {
        "run_history": {
            "goals": [
                {
                    "id": "g1",
                    "latest_runs": [
                        {
                            "classification": "quota_monitor_poll",
                            "agent_id": "agent-a",
                            "generated_at": "2026-12-28T01:00:00Z",
                            "monitor_event": {
                                "monitor_mode": "monitor_quiet_until_material_transition"
                            },
                            "state": {"next_action": "X" * (10 * 1024 * 1024)},
                        }
                    ],
                }
            ]
        }
    }
    debt = mod.build_monitor_debt_arbitration(payload, goal_id="g1", agent_id="agent-a", threshold=1)
    assert calls == ["quota.recent_runs.project"]
    assert debt["active"] is True
    assert debt["consecutive_unchanged_monitor_turns"] == 1
