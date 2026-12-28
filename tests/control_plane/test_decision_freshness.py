from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

from loopx.control_plane import effect_runtime
from loopx.control_plane.runtime import decision_freshness as mod


def test_decision_freshness_summary_and_warning_parity_and_empty_short_circuit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixed_now = datetime(2026, 12, 25, 0, 0, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(mod, "now_utc", lambda: fixed_now)

    calls: list[str] = []
    real_call = effect_runtime.effect_runtime_projection_result

    def spy_call(method: str, params: dict[str, Any]) -> Any:
        calls.append(method)
        return real_call(method, params)

    monkeypatch.setattr(mod, "effect_runtime_projection_result", spy_call)

    # Empty warning inputs short-circuit with 0 RPCs
    assert mod.decision_freshness_warning({}, goal_id="goal-a") is None
    assert (
        mod.decision_freshness_warning(
            {"decision_freshness_summary": {"items": []}}, goal_id="goal-a"
        )
        is None
    )
    assert calls == []

    history = {
        "runs": [
            {
                "goal_id": "goal-a",
                "generated_at": (fixed_now - timedelta(days=10)).isoformat(),
                "classification": "human_reward_recorded",
                "human_reward": {"score": 1},
                "huge_ignored_blob": "X" * (10 * 1024 * 1024),
            },
            {
                "goal_id": "goal-a",
                "generated_at": (fixed_now - timedelta(days=1)).isoformat(),
                "classification": "state_refreshed",
            },
            {
                "goal_id": "goal-b",
                "generated_at": (fixed_now - timedelta(hours=12)).isoformat(),
                "classification": "operator_gate_recorded",
                "operator_gate": {"decision": "approve"},
            },
        ]
    }
    summary = mod.build_decision_freshness_summary(
        history,
        parse_timestamp=lambda v: datetime.fromisoformat(v) if isinstance(v, str) else None,
        decision_event_kinds=lambda run: mod.decision_event_kinds(
            run, decision_classifications={"operator_gate_recorded"}
        ),
        event_class_for_run=lambda run: (
            "decision" if "reward" in str(run.get("classification") or "") else "state"
        ),
        blank_event_class_counts=lambda: {"decision": 0, "state": 0},
    )
    # Single O(1) RPC for the whole summary
    assert calls == ["runtime.decision_freshness.project"]
    assert summary["summary"] == {
        "decision_count": 2,
        "stale_count": 1,
        "rebase_required_count": 1,
        "fresh_count": 1,
    }
    assert summary["items"][0]["goal_id"] == "goal-a"
    assert summary["items"][0]["age_days"] == 10.0
    assert summary["items"][0]["freshness_state"] == "stale_rebase_required"
    assert summary["items"][1]["goal_id"] == "goal-b"
    assert summary["items"][1]["age_days"] == 0.5
    assert summary["items"][1]["freshness_state"] == "fresh"

    calls.clear()
    warning = mod.decision_freshness_warning(
        {"decision_freshness_summary": summary, "unrelated_blob": "Y" * (10 * 1024 * 1024)},
        goal_id="goal-a",
    )
    assert calls == ["runtime.decision_freshness.project"]
    assert warning is not None
    assert warning["rebase_required_count"] == 1
    assert warning["global_stale_count"] == 1


@pytest.mark.parametrize(
    ("offset_seconds", "expects_warning"),
    [
        (431, False),
        (432, True),
        (433, True),
    ],
)
def test_truncation_boundary_age_days_rounding_preserves_target_warning(
    monkeypatch: pytest.MonkeyPatch,
    offset_seconds: int,
    expects_warning: bool,
) -> None:
    fixed_now = datetime(2026, 12, 25, 0, 0, 0, tzinfo=timezone.utc)
    monkeypatch.setattr(mod, "now_utc", lambda: fixed_now)

    runs = [
        {
            "goal_id": f"goal-old-{idx}",
            "generated_at": (fixed_now - timedelta(days=10) + timedelta(seconds=idx)).isoformat(),
            "classification": "operator_gate_recorded",
            "operator_gate": {"decision": "approve"},
        }
        for idx in range(11)
    ] + [
        {
            "goal_id": "goal-target",
            "generated_at": (fixed_now - timedelta(days=8, seconds=offset_seconds)).isoformat(),
            "classification": "operator_gate_recorded",
            "operator_gate": {"decision": "approve"},
        },
        {
            "goal_id": "goal-newer",
            "generated_at": (fixed_now - timedelta(days=8, seconds=350)).isoformat(),
            "classification": "operator_gate_recorded",
            "operator_gate": {"decision": "approve"},
        },
    ]

    summary = mod.build_decision_freshness_summary(
        {"runs": runs},
        parse_timestamp=lambda v: datetime.fromisoformat(v) if isinstance(v, str) else None,
        decision_event_kinds=lambda run: mod.decision_event_kinds(
            run, decision_classifications={"operator_gate_recorded"}
        ),
        event_class_for_run=lambda _run: "decision",
        blank_event_class_counts=lambda: {"decision": 0},
    )
    assert len(summary["items"]) == 12
    assert (summary["items"][-1]["goal_id"] == "goal-target") is expects_warning
    warning = mod.decision_freshness_warning(
        {"decision_freshness_summary": summary},
        goal_id="goal-target",
    )
    assert (warning is not None) is expects_warning
