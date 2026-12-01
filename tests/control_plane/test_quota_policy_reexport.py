from __future__ import annotations

import loopx.control_plane.quota.policy_constants as policy_constants
import loopx.quota as quota
from loopx.quota import (
    AUTONOMOUS_CANDIDATE_CONTEXT_FIELDS,
    MONITOR_DUE_ITEM_LIMIT,
)


REEXPORTED_NAMES = (
    "DEFAULT_COMPUTE_QUOTA",
    "DEFAULT_WINDOW_HOURS",
    "DEFAULT_SLOT_MINUTES",
    "FOCUS_WAIT_LIFECYCLE_MARKERS",
    "FOCUS_WAIT_REASON",
    "AUTONOMOUS_CANDIDATE_CONTEXT_FIELDS",
    "SELF_REPAIR_SPEND_ACTIONS",
    "MONITOR_DUE_ITEM_LIMIT",
)


def test_quota_reexports_policy_constants_unchanged() -> None:
    for name in REEXPORTED_NAMES:
        status_value = getattr(quota, name)
        read_model_value = getattr(policy_constants, name)
        assert status_value == read_model_value
        assert type(status_value) is type(read_model_value)
    assert AUTONOMOUS_CANDIDATE_CONTEXT_FIELDS == policy_constants.AUTONOMOUS_CANDIDATE_CONTEXT_FIELDS
    assert MONITOR_DUE_ITEM_LIMIT == policy_constants.MONITOR_DUE_ITEM_LIMIT


def test_quota_policy_values_are_stable() -> None:
    assert quota.DEFAULT_COMPUTE_QUOTA == 1.0
    assert quota.DEFAULT_WINDOW_HOURS == 24
    assert quota.DEFAULT_SLOT_MINUTES == 1
    assert "focus_wait" in quota.FOCUS_WAIT_LIFECYCLE_MARKERS
    assert quota.MONITOR_DUE_ITEM_LIMIT == 1


def test_build_adaptive_task_orchestration_contract_pins_request_runtime_revision(
    monkeypatch,
) -> None:
    from loopx.control_plane import effect_runtime
    from loopx.control_plane.quota import task_orchestration_admission

    revisions: list[object] = []

    def _spy(method: str, params: dict, **kwargs):
        revisions.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        return {"admitted": True}

    monkeypatch.setattr(task_orchestration_admission, "effect_runtime_result", _spy)
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    contract = task_orchestration_admission.build_adaptive_task_orchestration_contract(
        agent_id="antigravity",
        agent_identity={"registered_agents": ["antigravity"]},
        goal_boundary={},
        orchestration={},
        raw_agent_todo_summary=None,
        raw_user_todo_summary=None,
        agent_todo_source_items=[],
        user_todo_source_items=[],
        available_capabilities=["network"],
        parent_goal_id=None,
        max_children=1,
    )
    assert contract == {"admitted": True}
    assert len(revisions) == 1 and revisions[0] is not None
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
