from __future__ import annotations

from typing import Any

from ..effect_runtime import effect_runtime_projection_result

GOAL_START_SCHEMA_VERSION = "loopx_goal_start_command_v0"

_GOAL_START_CONTRACT_METHOD = "goal.start_contract.project"
_GOAL_START_CONTRACT_REQUEST_SCHEMA = "goal_start_contract_request_v0"


def goal_planner_contract(*, fine_grained: bool = False) -> dict[str, Any]:
    response = effect_runtime_projection_result(
        _GOAL_START_CONTRACT_METHOD,
        {
            "schema_version": _GOAL_START_CONTRACT_REQUEST_SCHEMA,
            "operation": "goal_planner_contract",
            "fine_grained": bool(fine_grained),
        },
    )
    planner = response.get("planner")
    if not isinstance(planner, dict):
        raise RuntimeError(
            "goal.start_contract.project(goal_planner_contract) "
            "returned non-object planner"
        )
    return planner


def build_goal_start_contract(
    *,
    goal_text: str | None,
    selected_capability_route: dict[str, Any] | None,
    connected: bool,
    agent_type: str,
    issue_fix_commands: dict[str, str],
    fine_grained: bool,
) -> dict[str, Any]:
    response = effect_runtime_projection_result(
        _GOAL_START_CONTRACT_METHOD,
        {
            "schema_version": _GOAL_START_CONTRACT_REQUEST_SCHEMA,
            "operation": "build_goal_start_contract",
            "goal_text": goal_text,
            "selected_capability_route": selected_capability_route,
            "connected": bool(connected),
            "agent_type": agent_type,
            "issue_fix_commands": dict(issue_fix_commands),
            "fine_grained": bool(fine_grained),
        },
    )
    contract = response.get("contract")
    if not isinstance(contract, dict):
        raise RuntimeError(
            "goal.start_contract.project(build_goal_start_contract) "
            "returned non-object contract"
        )
    return contract


def build_goal_start_prompt(
    *,
    goal_text: str | None,
    goal_id: str,
    agent_id: str | None,
    fine_grained: bool,
) -> str:
    response = effect_runtime_projection_result(
        _GOAL_START_CONTRACT_METHOD,
        {
            "schema_version": _GOAL_START_CONTRACT_REQUEST_SCHEMA,
            "operation": "build_goal_start_prompt",
            "goal_text": goal_text,
            "goal_id": goal_id,
            "agent_id": agent_id,
            "fine_grained": bool(fine_grained),
        },
    )
    prompt = response.get("prompt")
    if not isinstance(prompt, str):
        raise RuntimeError(
            "goal.start_contract.project(build_goal_start_prompt) "
            "returned non-string prompt"
        )
    return prompt
