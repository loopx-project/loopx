from __future__ import annotations

from collections.abc import Mapping

from ...turn_identity import normalize_turn_instance_id
from ..quota.effect_program import turn_reference
from ..quota.settlement import (
    SettlementPlan,
    build_turn_scoped_cli_settlement_plan,
)
from ..scheduler.execution_context import (
    APP_HEARTBEAT_SETTLEMENT_RUNTIME_PROFILES,
    SchedulerRuntimeProfile,
    VISIBLE_GOAL_SETTLEMENT_RUNTIME_PROFILES,
)


def build_accountable_work_item_settlement_plan(
    *,
    runtime_profile: SchedulerRuntimeProfile | None,
    goal_id: str,
    agent_id: str,
    todo_id: str | None,
    replan_obligation_id: str | None,
    scoped_cli_args: str,
    lifecycle_actor_args: str,
    turn_instance_id: str | None,
    delivery_boundary: str | None = None,
    command_prefix: str = "loopx",
    goal_ref: Mapping[str, object] | None = None,
    autonomous_replan: bool = False,
    handoff_mode: str | None = None,
    todo_task_class: str | None = None,
) -> SettlementPlan | None:
    # Only an App heartbeat may defer the Turn identity to its host shell.
    app = runtime_profile in APP_HEARTBEAT_SETTLEMENT_RUNTIME_PROFILES
    visible = runtime_profile in VISIBLE_GOAL_SETTLEMENT_RUNTIME_PROFILES
    if not (app or visible or runtime_profile is SchedulerRuntimeProfile.GENERIC_CLI_AGENT_LOOP):
        return None
    turn = normalize_turn_instance_id(turn_instance_id)
    if turn is None and not app:
        return None
    return build_turn_scoped_cli_settlement_plan(
        goal_id=goal_id, agent_id=agent_id, todo_id=todo_id, replan_obligation_id=replan_obligation_id,
        turn_instance_id=turn_reference(turn), command_prefix=command_prefix,
        quota_spend_source="visible-goal" if visible and not app else "heartbeat",
        scoped_cli_args=scoped_cli_args, lifecycle_actor_args=lifecycle_actor_args,
        delivery_boundary=delivery_boundary, goal_ref=goal_ref, autonomous_replan=autonomous_replan,
        handoff_mode=handoff_mode, todo_task_class=todo_task_class,
    )
