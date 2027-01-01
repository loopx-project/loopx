from __future__ import annotations

from typing import Any

import pytest

from loopx.control_plane.effect_runtime import (
    EffectRuntimeRejected,
    effect_runtime_projection_result,
)
from loopx.control_plane.goals.start_contract import (
    build_goal_start_contract,
    build_goal_start_prompt,
    goal_planner_contract,
)

_ISSUE_FIX_COMMANDS = {
    "issue_fix_workflow_plan_template": "loopx plan",
    "issue_fix_feasibility_template": "loopx decide",
    "issue_fix_reviewer_request_template": "loopx review-req",
    "issue_fix_pr_lifecycle_template": "loopx pr-mon",
}


@pytest.mark.parametrize("goal_text", [None, "推进控制面 TS 迁移"])
@pytest.mark.parametrize("fine_grained", [False, True])
@pytest.mark.parametrize("issue_fix_commands", [{}, _ISSUE_FIX_COMMANDS])
def test_start_contract_python_and_rpc_parity(
    goal_text: str | None,
    fine_grained: bool,
    issue_fix_commands: dict[str, str],
) -> None:
    via_python = build_goal_start_contract(
        goal_text=goal_text,
        selected_capability_route={"capability_id": "issue-fix"} if issue_fix_commands else None,
        connected=True,
        agent_type="agy",
        issue_fix_commands=issue_fix_commands,
        fine_grained=fine_grained,
    )
    via_rpc = effect_runtime_projection_result(
        "goal.start_contract.project",
        {
            "schema_version": "goal_start_contract_request_v0",
            "operation": "build_goal_start_contract",
            "goal_text": goal_text,
            "selected_capability_route": (
                {"capability_id": "issue-fix"} if issue_fix_commands else None
            ),
            "connected": True,
            "agent_type": "agy",
            "issue_fix_commands": issue_fix_commands,
            "fine_grained": fine_grained,
        },
    )["contract"]
    assert via_python == via_rpc
    assert via_python["connected_at_preview_time"] is True
    assert ("turn_mode" in via_python) is fine_grained


@pytest.mark.parametrize("bad_flag", ["false", None])
def test_invalid_boolean_flags_rejected_consistently_by_python_and_rpc(
    bad_flag: Any,
) -> None:
    with pytest.raises(EffectRuntimeRejected, match="connected must be a boolean"):
        build_goal_start_contract(
            goal_text="x",
            selected_capability_route=None,
            connected=bad_flag,
            agent_type="agy",
            issue_fix_commands={},
            fine_grained=False,
        )
    with pytest.raises(EffectRuntimeRejected, match="connected must be a boolean"):
        effect_runtime_projection_result(
            "goal.start_contract.project",
            {
                "schema_version": "goal_start_contract_request_v0",
                "operation": "build_goal_start_contract",
                "goal_text": "x",
                "selected_capability_route": None,
                "connected": bad_flag,
                "agent_type": "agy",
                "issue_fix_commands": {},
                "fine_grained": False,
            },
        )

    with pytest.raises(EffectRuntimeRejected, match="fine_grained must be a boolean"):
        build_goal_start_contract(
            goal_text="x",
            selected_capability_route=None,
            connected=False,
            agent_type="agy",
            issue_fix_commands={},
            fine_grained=bad_flag,
        )
    with pytest.raises(EffectRuntimeRejected, match="fine_grained must be a boolean"):
        goal_planner_contract(fine_grained=bad_flag)
    with pytest.raises(EffectRuntimeRejected, match="fine_grained must be a boolean"):
        build_goal_start_prompt(
            goal_text="x",
            goal_id="goal-1",
            agent_id=None,
            fine_grained=bad_flag,
        )
