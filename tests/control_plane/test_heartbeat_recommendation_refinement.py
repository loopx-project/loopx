from __future__ import annotations

import pytest

from loopx.control_plane.quota.heartbeat_recommendation import (
    build_heartbeat_recommendation,
)


def _refine(**overrides: object) -> dict[str, object]:
    # Drive the same single packet as quota should-run, including the base choice.
    values = dict(
        goal_id="example", state="eligible", should_run=True, user_todo_summary=None,
        agent_todo_summary={"open_count": 1}, select_replan_obligation=False,
        work_lane_contract={"lane": "advancement", "must_attempt_work": True},
    )
    values.update(overrides)
    return build_heartbeat_recommendation({}, **values)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("action", "mode", "notify"),
    [
        ("repair_bridge", "repair_capability_bridge", "DONT_NOTIFY"),
        ("ask_owner", "ask_owner_for_capability", "NOTIFY"),
        ("skip", "capability_skip", "DONT_NOTIFY"),
    ],
)
def test_capability_gate_refines_recommendation(
    action: str,
    mode: str,
    notify: str,
) -> None:
    recommendation = _refine(
        capability_gate={"action": action, "reason": f"{action} reason"},
    )

    assert recommendation["recommended_mode"] == mode
    assert recommendation["notify"] == notify
    assert recommendation["reason"] == f"{action} reason"


def test_guards_share_one_policy_request(monkeypatch: pytest.MonkeyPatch) -> None:
    from loopx.control_plane.quota import heartbeat_recommendation as guidance

    invoke = guidance.effect_runtime_result
    calls = []

    def count(method, params):
        calls.append(method)
        return invoke(method, params)

    monkeypatch.setattr(guidance, "effect_runtime_result", count)
    result = _refine(workspace_guard={"reason": "workspace"}, capability_gate={"action": "skip"})
    assert result["recommended_mode"] == "repair_agent_workspace"
    assert calls == ["quota.heartbeat_guidance.build"]
    recovery = guidance.build_action_selection_recovery_recommendation(reason="selection unavailable")
    assert recovery["recommended_mode"] == "quota_skip"
    assert calls[-1] == "quota.heartbeat_guidance.action_selection_recovery"


def test_monitor_fallback_preserves_base_recommendation() -> None:
    recommendation = _refine(
        capability_gate={"action": "skip", "reason": "missing capability"},
        capability_monitor_fallback={"selected": True},
    )

    assert recommendation["recommended_mode"] == "steering_audit_then_one_step"
    assert recommendation == _refine()


def test_automation_upgrade_overrides_workspace_and_capability_guidance() -> None:
    recommendation = _refine(
        capability_gate={"action": "repair_bridge", "reason": "repair capability"},
        workspace_guard={"reason": "repair workspace"},
        automation_prompt_upgrade={"reason": "upgrade automation"},
        automation_prompt_upgrade_required=True,
    )

    assert recommendation["recommended_mode"] == "automation_prompt_upgrade"
    assert recommendation["notify"] == "DONT_NOTIFY"
    assert recommendation["reason"] == "upgrade automation"


def test_workspace_guard_overrides_capability_guidance() -> None:
    recommendation = _refine(
        capability_gate={"action": "ask_owner", "reason": "ask owner"},
        workspace_guard={"reason": "repair workspace"},
    )

    assert recommendation["recommended_mode"] == "repair_agent_workspace"
    assert recommendation["notify"] == "DONT_NOTIFY"
    assert recommendation["reason"] == "repair workspace"


def test_blocked_priority_fallback_only_notifies_for_runnable_turn() -> None:
    fallback = {
        "notify_user": True,
        "reason": "blocked priority requires notice",
    }

    runnable = _refine(blocked_priority_fallback=fallback)
    skipped = _refine(should_run=False, blocked_priority_fallback=fallback)

    assert runnable["blocked_priority_fallback"] == fallback
    assert runnable["notify"] == "NOTIFY"
    assert runnable["reason"] == "blocked priority requires notice"
    assert "blocked_priority_fallback" not in skipped
    assert skipped["notify"] == "DONT_NOTIFY"
