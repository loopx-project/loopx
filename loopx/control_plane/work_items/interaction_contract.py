from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
import json
import shlex
from typing import TypedDict, cast

from ..goals.acceptance_readback import configured_checks
from ..quota.blocked_transition_notice import blocked_priority_fallback_owner_reason
from ..quota.effective_action import EffectiveAction
from ..quota.effect_program import required_environment_arg
from ..quota.execution_preparation import attach_interaction_execution_preparation
from ..effect_runtime import effect_runtime_request_scope, effect_runtime_result

from ...install_contract import render_host_cli_command

from ..agents.agent_scope_frontier import AgentScopeFrontierAction
from ..agents.capability_gate import runtime_capabilities_for_cli_projection
from ..agents.workspace_guard import (
    delivery_workspace_refresh_hint,
    workspace_guard_missing_task_repository,
)
from ..goals.goal_frontier import AUTONOMOUS_REPLAN_REQUIRED_MODE
from ..goals.goal_vision_read_model import cli_vision_audit_view
from ..goals.goal_vision_wait import exact_blocked_successor_wait_state
from ..quota.settlement import (
    SettlementIdentity,
    SettlementStepKind,
    settlement_binding_args,
    settlement_step_command,
    turn_instance_arg,
)
from ..quota.spend_sources import (
    build_quota_spend_action,
    host_goal_turn_reentry_action,
    host_goal_turn_reentry_required,
    host_goal_turn_start_args,
    quota_spend_source_for_execution_context,
)
from ..scheduler.arbitration import SchedulerArbitration, _scheduler_arbitration_facts
from ..scheduler.execution_context import (
    APP_HEARTBEAT_SETTLEMENT_RUNTIME_PROFILES,
    SchedulerExecutionContextResolution,
    render_scheduler_execution_args,
    resolve_scheduler_execution_context,
    scheduler_runtime_profile_for_execution_context,
)
from ..todos.contract import (
    TODO_TASK_CLASS_MONITOR,
    TODO_TASK_CLASS_USER_ACTION,
    normalize_todo_id,
    normalize_todo_replan_obligation_id,
)
from ..todos.todo_semantics import todo_item_task_class
from ..todos.user_gate import has_only_open_user_actions, open_todo_count, open_user_gate_todo_items
from ..todos.write_hint import build_capability_resolution_writeback_actions
from .autonomous_replan_obligation import (
    build_autonomous_replan_cli_actions,
    replan_obligation_id_from_packet,
    todo_lifecycle_settlement_obligation,
)
from .accountable_settlement import build_accountable_work_item_settlement_plan
from . import action_selection_contract as selection
from . import runtime_capability_reentry as capability_reentry_adapter
from .primary_action import (
    build_primary_action_projection,
    primary_action_instruction_facts,
    protocol_action_label as _protocol_action_label,
    protocol_action_text,
)
from .replan_settlement import project_replan_settlement_contract
from .unsettled_host_turn_contract import recovery_cli_actions
from .user_action_frontier import user_action_owns_empty_agent_lane

INTERACTION_CONTRACT_SCHEMA_VERSION = "loopx_interaction_contract_v0"
INTERACTION_RESPONSE_PLAN_SCHEMA_VERSION = "interaction_response_plan_v0"
AUXILIARY_MONITOR_POLL_CLI_SCHEMA_VERSION = "auxiliary_monitor_poll_cli_v0"
AUXILIARY_MONITOR_OBSERVATION_INPUT_SCHEMA_VERSION = (
    "auxiliary_monitor_observation_input_v0"
)
AUXILIARY_MONITOR_RESULT_HASH_ENV = "LOOPX_MONITOR_RESULT_HASH"
MONITOR_RESULT_HASH_INSTRUCTION = (
    "Set the hash from the actual observation before polling. "
    "PowerShell: `$env:LOOPX_MONITOR_RESULT_HASH = '<actual-observation-digest>'`; "
    "POSIX: `export LOOPX_MONITOR_RESULT_HASH='<actual-observation-digest>'`."
)


_SchedulerExecutionContext = (
    Mapping[str, object] | SchedulerExecutionContextResolution | None
)


class _InteractionContractRequired(TypedDict):
    schema_version: str
    mode: str
    user_channel: dict[str, object]
    agent_channel: dict[str, object]
    cli_channel: dict[str, object]


class InteractionContractPacket(_InteractionContractRequired, total=False):
    response_plan: dict[str, object]
    fallback_policy: dict[str, object]


class _InteractionExecutionDecision(TypedDict):
    schema_version: str
    mode: str
    must_attempt: bool
    delivery_allowed: bool
    quiet_noop_allowed: bool
    primary_action: str | None


def _as_mapping(value: object) -> Mapping[str, object]:
    return cast(Mapping[str, object], value) if isinstance(value, Mapping) else {}


def _optional_dict(value: object) -> dict[str, object] | None:
    return cast(dict[str, object], value) if isinstance(value, dict) else None


def _optional_str(value: object) -> str | None:
    if value is None:
        return None
    return str(value) or None


def _optional_scheduler_args(
    scheduler_execution_context: _SchedulerExecutionContext,
) -> str:
    try:
        return render_scheduler_execution_args(
            scheduler_execution_context=scheduler_execution_context,
        )
    except ValueError:
        return ""


def _blocked_successor_wait_observation_required(payload: Mapping[str, object]) -> bool:
    wait = exact_blocked_successor_wait_state(payload)
    if payload.get("effective_action") != AgentScopeFrontierAction.AGENT_SCOPE_WAIT.value or not wait:
        return False
    identity = payload.get("agent_identity")
    agent_id = identity.get("agent_id") if isinstance(identity, Mapping) else None
    result = effect_runtime_result("work_item.blocked_wait_observation.project", {
        "effective_action": payload.get("effective_action"),
        "agent_id": agent_id,
        "vision_wait_state": wait,
        "heartbeat_receipt": payload.get("heartbeat_receipt"),
    })
    return result["required"] is True


def _user_todo_item_is_explicitly_non_gating(item: Mapping[str, object]) -> bool:
    if item.get("gating") is False or item.get("non_gating") is True:
        return True
    if todo_item_task_class(item) in {
        TODO_TASK_CLASS_MONITOR,
        TODO_TASK_CLASS_USER_ACTION,
    }:
        return True
    action_kind = str(item.get("action_kind") or "").strip().lower()
    return action_kind in {
        "monitor",
        "observe",
        "watch",
        "fyi",
        "informational",
        "non_gating",
    }


def _todo_action_labels(
    items: object,
    predicate: Callable[[Mapping[str, object]], bool],
    *,
    limit: int,
) -> list[str]:
    if not isinstance(items, list):
        return []
    actions: list[str] = []
    for item in items:
        if not isinstance(item, dict) or not predicate(item):
            continue
        text = _protocol_action_label(item.get("text"))
        if not text:
            continue
        actions.append(text)
        if len(actions) >= limit:
            break
    return actions


def user_channel_action_todo_actions(summary: object, *, limit: int = 3) -> list[str]:
    if not isinstance(summary, dict):
        return []
    return _todo_action_labels(
        summary.get("first_open_items"),
        lambda item: not _user_todo_item_is_explicitly_non_gating(item),
        limit=limit,
    )


def user_channel_notice_todo_actions(summary: object, *, limit: int = 3) -> list[str]:
    if not isinstance(summary, dict):
        return []
    source_items = summary.get("user_action_items")
    if not isinstance(source_items, list):
        source_items = summary.get("first_open_items")
    return _todo_action_labels(
        source_items,
        lambda item: todo_item_task_class(item) == TODO_TASK_CLASS_USER_ACTION,
        limit=limit,
    )


def _user_channel_suppressed(payload: Mapping[str, object]) -> bool:
    return (
        payload.get("effective_action") == EffectiveAction.HEARTBEAT_SETTLED_SKIP.value
        or payload.get("agent_work_mode") == "monitor_only"
        or _user_gate_scope_projection_repair_active(payload)
        or _user_gate_notification_suppressed(payload)
    )


def user_channel_action_required(payload: dict[str, object]) -> bool:
    if _user_channel_suppressed(payload):
        return False
    if (
        has_only_open_user_actions(_optional_dict(payload.get("user_todo_summary")))
        and exact_blocked_successor_wait_state(payload)
        and not _blocked_successor_wait_observation_required(payload)
    ):
        # A proven automatic wait is existing Agent work, not an empty lane
        # owned by an unrelated optional notice. Keep actual gates unchanged.
        return False
    obligation = payload.get("autonomous_replan_obligation")
    if isinstance(obligation, dict) and obligation.get("required") is True:
        # An active replan obligation owns the frontier; a non-blocking user
        # action must not mask the agent-side work it obligates.
        return False
    return bool(payload.get("requires_user_action")) or bool(
        user_channel_action_todo_actions(payload.get("user_todo_summary"))
    ) or user_action_owns_empty_agent_lane(payload)


def _user_gate_notification_suppressed(payload: Mapping[str, object]) -> bool:
    cooldown = payload.get("user_gate_notification_cooldown")
    return isinstance(cooldown, dict) and cooldown.get("notification_suppressed") is True


def _user_gate_scope_projection_repair_active(payload: Mapping[str, object]) -> bool:
    repair = payload.get("stall_self_repair")
    return bool(
        isinstance(repair, dict)
        and repair.get("trigger")
        in {
            "user_gate_scope_projection_drift",
            "runtime_capability_user_gate_overreach",
        }
    )


def _capability_resolution_user_actions(payload: Mapping[str, object]) -> list[str]:
    capability_gate = _as_mapping(payload.get("capability_gate"))
    if not capability_gate.get("owner_missing"):
        return []
    owner_action = protocol_action_text(capability_gate.get("owner_action"))
    return [owner_action] if owner_action else []


def finalize_user_gate_notification_cooldown(
    payload: dict[str, object],
    *,
    available_capabilities: object = None,
    scheduler_execution_context: _SchedulerExecutionContext = None,
    turn_instance_id: str | None = None,
    runtime_root: str | None = None,
    registry_path: str | None = None,
) -> None:
    cooldown = _as_mapping(payload.get("scheduler_hint")).get(
        "user_gate_notification_cooldown"
    )
    if isinstance(cooldown, dict):
        payload["user_gate_notification_cooldown"] = dict(cooldown)
    suppressed = _user_gate_notification_suppressed(payload)
    if suppressed:
        payload["pending_user_action"] = bool(
            payload.get("requires_user_action")
            or user_channel_action_todo_actions(payload.get("user_todo_summary"))
        )
        payload["requires_user_action"] = False
    if suppressed or not isinstance(payload.get("interaction_contract"), dict):
        payload["interaction_contract"] = build_interaction_contract(
            payload,
            available_capabilities=available_capabilities,
            scheduler_execution_context=scheduler_execution_context,
            turn_instance_id=turn_instance_id,
            runtime_root=runtime_root,
            registry_path=registry_path,
        )
    attach_user_action_compat_fields(payload)


def projected_user_channel_actions(
    payload: dict[str, object],
    *,
    limit: int = 3,
) -> list[str]:
    if _user_channel_suppressed(payload):
        return []
    actions = user_channel_action_todo_actions(
        payload.get("user_todo_summary"),
        limit=limit,
    )
    if actions:
        return actions
    notices = user_channel_notice_todo_actions(
        payload.get("user_todo_summary"),
        limit=limit,
    )
    if notices:
        return notices
    capability_actions = _capability_resolution_user_actions(payload)
    if capability_actions:
        return capability_actions[:limit]
    if not user_channel_action_required(payload):
        return []
    for key in ("gate_prompt", "operator_question", "open_todo_notify_reason"):
        text = protocol_action_text(payload.get(key))
        if text:
            return [text]
    return []


def attach_user_action_compat_fields(payload: dict[str, object]) -> None:
    action_required = user_channel_action_required(payload)
    payload["requires_user_action"] = action_required
    payload["action_required"] = action_required
    if _user_gate_scope_projection_repair_active(payload):
        for key in ("notify_user_on_gate", "gate_prompt", "open_todo_notify_reason"):
            payload.pop(key, None)
    payload["open_count"] = open_todo_count(_optional_dict(payload.get("user_todo_summary")))


def _project_interaction_execution(
    payload: Mapping[str, object],
    *,
    user_required: bool,
    blocked_successor_wait_observation: bool,
    agent_scope_frontier_actions: Collection[str],
    include_primary_action: bool = False,
) -> _InteractionExecutionDecision:
    """Transport bounded facts; TypeScript owns mode and execution permission."""

    obligation = payload.get("execution_obligation")
    if isinstance(obligation, Mapping):
        projected_obligation: object = {
            field: obligation[field]
            for field in ("must_attempt_work", "delivery_allowed")
            if field in obligation
        }
        obligation_kind = str(obligation.get("kind") or "")
    else:
        projected_obligation = obligation
        obligation_kind = ""
    heartbeat = _as_mapping(payload.get("heartbeat_recommendation"))
    request: dict[str, object] = {
        "schema_version": "interaction_execution_facts_v0",
        "effective_action": payload.get("effective_action"),
        "state": payload.get("state"),
        "canonical_execution": projected_obligation,
        "normal_delivery_allowed": payload.get("normal_delivery_allowed"),
        "recovery_delivery_allowed": payload.get("recovery_delivery_allowed"),
        "self_repair_allowed": payload.get("self_repair_allowed"),
        "user_required": user_required,
        "scoped_user_gate_fallback": isinstance(
            payload.get("scoped_user_gate_fallback"), Mapping
        ),
        "user_gate_notification_suppressed": _user_gate_notification_suppressed(payload),
        "notify_user_on_gate": bool(payload.get("notify_user_on_gate")),
        "notify_user_on_open_todo": bool(payload.get("notify_user_on_open_todo")),
        "stop_if_unchanged": heartbeat.get("stop_if_unchanged") is True,
        "blocked_successor_wait_observation": blocked_successor_wait_observation,
        "observation_required": (
            obligation_kind == "external_evidence_observation_required"
        ),
        "replan_required": obligation_kind == AUTONOMOUS_REPLAN_REQUIRED_MODE,
        "agent_scope_frontier_actions": list(agent_scope_frontier_actions),
    }
    if include_primary_action:
        request["primary_action_facts"] = primary_action_instruction_facts(dict(payload))
        request["selection_packet"] = selection.action_selection_context(payload)
    result = effect_runtime_result(
        "work_item.interaction_execution.project", request
    )
    if not isinstance(result, dict):
        raise TypeError("typed interaction execution returned an invalid projection")
    mode = result.get("mode")
    if result.get("schema_version") != "interaction_execution_decision_v0":
        raise TypeError("typed interaction execution returned an invalid schema")
    if not isinstance(mode, str) or not mode:
        raise TypeError("typed interaction execution returned an invalid mode")
    for field in ("must_attempt", "delivery_allowed", "quiet_noop_allowed"):
        if type(result.get(field)) is not bool:
            raise TypeError(
                f"typed interaction execution returned invalid {field}"
            )
    if "primary_action" in result and result["primary_action"] is not None and not isinstance(result["primary_action"], str):
        raise TypeError("typed interaction execution returned an invalid primary action")
    return cast(_InteractionExecutionDecision, result)


def _scoped_cli_args(
    agent_identity: Mapping[str, object],
    *,
    available_capabilities: object,
) -> str:
    agent_id = str(agent_identity.get("agent_id") or "").strip()
    if not agent_id:
        return ""
    capability_args = "".join(
        f" --available-capability {shlex.quote(capability)}"
        for capability in runtime_capabilities_for_cli_projection(
            available_capabilities
        )
    )
    return f" --agent-id {agent_id}{capability_args}"


def _goal_ref_cli_arg(payload: Mapping[str, object]) -> str:
    value = payload.get("goal_ref")
    if value is None:
        return ""
    if not isinstance(value, Mapping):
        raise ValueError("interaction GoalRef must be an object")
    from ..goals.source_session_registry_state import exact_goal_ref

    goal_ref = exact_goal_ref(
        str(value.get("goal_id") or ""),
        str(value.get("goal_instance_id") or ""),
    )
    if goal_ref["goal_id"] != str(payload.get("goal_id") or "").strip():
        raise ValueError("interaction GoalRef does not match goal_id")
    return (
        " --goal-instance-id "
        + shlex.quote(goal_ref["goal_instance_id"])
    )


def _primary_due_monitor(payload: Mapping[str, object], *, mode: str) -> Mapping[str, object] | None:
    if mode not in {"monitor_due", "bounded_delivery", "bounded_delivery_with_user_notice", "scoped_user_gate_fallback"}:
        return None
    lane = payload.get("work_lane_contract")
    selected = payload.get("selected_todo")
    if (isinstance(lane, Mapping) and lane.get("obligation") == "attempt_due_monitor"
            and lane.get("must_attempt_work") is True and isinstance(selected, Mapping)
            and selected.get("task_class") == TODO_TASK_CLASS_MONITOR
            and selected.get("todo_id") == lane.get("selected_todo_id")):
        return selected
    return None


# Observation is evidence, never an owner decision: no completion command is projected.
# Keep the text free of quote characters; consumers shlex-split every action.
MONITOR_USER_GATE_NOTICE = (
    "A Monitor observation never completes or approves a User gate. Do not pass the id or claim proof "
    "of this Turn to a gate completion, and do not attach evidence to a gate through todo update. "
    "Record the observation with the poll below and yield. Work that may continue on an observed change "
    "without an owner decision belongs in the successor of that poll (--material-change with "
    "--next-agent-todo), not behind a User gate."
)


def _turn_scoped_cli_settlement_context(
    payload: Mapping[str, object],
    *,
    available_capabilities: object,
    scheduler_execution_context: _SchedulerExecutionContext,
    turn_instance_id: str | None = None,
    runtime_root: str | None = None,
    registry_path: str | None = None,
) -> tuple[dict[str, object] | None, dict[str, object] | None]:
    if selection.action_portfolio_requires_explicit_selection(payload):
        return None, None
    if payload.get("effective_action") in {
        EffectiveAction.LARK_INBOX_REPLY_DUE.value,
        EffectiveAction.OPERATOR_INBOX_MATERIAL_REVIEW_DUE.value,
    }:
        return None, None
    agent_identity = _as_mapping(payload.get("agent_identity"))
    selected_todo = _as_mapping(payload.get("selected_todo"))
    goal_id = str(payload.get("goal_id") or "").strip()
    agent_id = str(agent_identity.get("agent_id") or "").strip()
    selected_todo_id = normalize_todo_id(selected_todo.get("todo_id"))
    receipt = payload.get("heartbeat_receipt")
    replan_packet = payload.get("replan_action_packet")
    replan_settlement_only = isinstance(replan_packet, Mapping) and replan_packet.get("settlement_only") is True
    if (replan_settlement_only and isinstance(receipt, Mapping)
            and receipt.get("settlement_identity") is not None):
        identity = SettlementIdentity.from_runtime_payload(receipt["settlement_identity"])
        if (identity.goal_id, identity.agent_id, identity.turn_instance_id) != (goal_id, agent_id, turn_instance_id):
            raise ValueError("receipt settlement projection does not match the original Goal/Agent/Turn")
        selected_todo_id = identity.todo_id
    semantic_replan_obligation_id = replan_obligation_id_from_packet(
        payload.get("replan_action_packet")
    )
    replan_settlement_contract = None
    todo_id = selected_todo_id
    replan_obligation_id = None
    if semantic_replan_obligation_id is not None:
        replan_settlement_contract = project_replan_settlement_contract(
            selected_todo_id=selected_todo_id,
            semantic_replan_obligation_id=semantic_replan_obligation_id,
        )
        binding = replan_settlement_contract["settlement_binding"]
        if binding["kind"] == "todo":
            todo_id = normalize_todo_id(binding["id"])
        else:
            todo_id = None
            replan_obligation_id = normalize_todo_replan_obligation_id(
                binding["id"]
            )
    if not goal_id or not agent_id or bool(todo_id) == bool(replan_obligation_id):
        return None, replan_settlement_contract
    scoped_cli_args = _scoped_cli_args(
        agent_identity,
        available_capabilities=available_capabilities,
    )
    raw_goal_ref = payload.get("goal_ref")
    task_class = selected_todo.get("task_class")
    plan = build_accountable_work_item_settlement_plan(
        runtime_profile=scheduler_runtime_profile_for_execution_context(
            scheduler_execution_context
        ),
        goal_id=goal_id,
        agent_id=agent_id,
        command_prefix=selection.render_cli_command_prefix(runtime_root=runtime_root, registry_path=registry_path),
        todo_id=todo_id,
        todo_task_class=(
            task_class if isinstance(task_class, str) and todo_id is not None
            and todo_id == selected_todo_id and not replan_settlement_only else None
        ),
        replan_obligation_id=replan_obligation_id,
        scoped_cli_args=scoped_cli_args,
        lifecycle_actor_args=f" --agent-id {shlex.quote(agent_id)}",
        handoff_mode=_optional_str(_as_mapping(payload.get("goal_boundary")).get("handoff_mode")),
        turn_instance_id=turn_instance_id,
        autonomous_replan=semantic_replan_obligation_id is not None,
        delivery_boundary=(
            str(selected_todo.get("delivery_boundary"))
            if selected_todo.get("delivery_boundary")
            == "in_flight_continuation"
            else None
        ),
        goal_ref=(
            cast(Mapping[str, object], raw_goal_ref)
            if isinstance(raw_goal_ref, Mapping)
            else None
        ),
    )
    if plan is None:
        return None, replan_settlement_contract
    cli_plan = plan.as_dict()
    owed = payload.get("settlement_owed")
    if (replan_settlement_only and isinstance(owed, Mapping)
            and owed.get("effect_id") == plan.identity.effect_id
            and owed.get("kind") == SettlementStepKind.QUOTA_SPEND.value):
        # Verified receipt progress already owns the remaining step. Keep
        # its original command and any conditional terminal closeout.
        cli_plan["ordered_steps"] = [
            step for step in cli_plan["ordered_steps"]
            if step["kind"] not in {SettlementStepKind.VALIDATION.value, SettlementStepKind.DURABLE_WRITEBACK.value}
        ]
    return cast(dict[str, object], cli_plan), cast(dict[str, object] | None, replan_settlement_contract)


def _selection_recovery_command(
    payload: Mapping[str, object], *, available_capabilities: object,
    scheduler_execution_context: _SchedulerExecutionContext,
    turn_instance_id: str | None, runtime_root: str | None,
    registry_path: str | None = None,
) -> str:
    identity = _as_mapping(payload.get("agent_identity"))
    return selection.action_selection_recovery_command(
        goal_id=str(payload.get("goal_id") or "<GOAL_ID>"),
        agent_id=_optional_str(identity.get("agent_id")),
        runtime_root=runtime_root, registry_path=registry_path,
        turn_instance_id=turn_instance_id, available_capabilities=available_capabilities,
        scheduler_args=_optional_scheduler_args(scheduler_execution_context),
    ) + _goal_ref_cli_arg(payload)


def _render_replan_successor_closeout_guard(
    *, settlement_plan: Mapping[str, object] | None,
    scheduler_args: str, typed_quota_guard: str,
) -> str | None:
    """Render this host's guard for an existing TS-owned pure replan identity."""
    if not scheduler_args or not settlement_plan:
        return None
    identity = settlement_plan.get("identity")
    if not isinstance(identity, Mapping) or identity.get("binding_kind") != "autonomous_replan":
        # Todo-bound replans retain their distinct closeout path.
        return None
    # The receipt recovers the obligation; should-run accepts only its Turn.
    return render_host_cli_command([
        *shlex.split(typed_quota_guard),
        "--turn-instance-id", str(identity["turn_instance_id"]),
    ])


def _build_cli_actions_request(
    payload: Mapping[str, object],
    *,
    mode: str,
    available_capabilities: object = None,
    scheduler_execution_context: _SchedulerExecutionContext = None,
    capability_reentry: Mapping[str, object] | None = None,
    capability_reentry_resolved: bool = False,
    settlement_plan: Mapping[str, object] | None = None,
    turn_instance_id: str | None = None,
    runtime_root: str | None = None,
    registry_path: str | None = None,
    recovery_lease_proof: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Transport bounded CLI-action facts; TypeScript owns mode routing and policy."""
    checkpoint_command = _as_mapping(payload.get("settlement_progress")).get("checkpoint_context_command")
    if isinstance(checkpoint_command, str):
        return {"mode": mode, "checkpoint_context_command": checkpoint_command}

    goal_id = str(payload.get("goal_id") or "<GOAL_ID>")
    command_prefix = selection.render_cli_command_prefix(runtime_root=runtime_root, registry_path=registry_path)
    host_shell_command_prefix = selection.render_cli_command_prefix(
        runtime_root=runtime_root, registry_path=registry_path, host_shell=True,
    )
    agent_identity = _as_mapping(payload.get("agent_identity"))
    scoped_cli_args = _scoped_cli_args(agent_identity, available_capabilities=available_capabilities)
    lifecycle_actor_args = (
        f" --agent-id {shlex.quote(str(agent_identity.get('agent_id')).strip())}"
        if agent_identity.get("agent_id")
        else ""
    )
    if settlement_plan is None:
        settlement_plan, _ = _turn_scoped_cli_settlement_context(
            payload, available_capabilities=available_capabilities,
            scheduler_execution_context=scheduler_execution_context,
            turn_instance_id=turn_instance_id, runtime_root=runtime_root, registry_path=registry_path,
        )
    settlement_args = settlement_binding_args(settlement_plan)
    scheduler_args = _optional_scheduler_args(scheduler_execution_context)
    goal_ref_arg = _goal_ref_cli_arg(payload)
    selection_template = selection.action_portfolio_selection_command_template(
        payload, scoped_cli_args=scoped_cli_args, scheduler_args=scheduler_args,
        turn_instance_id=turn_instance_id, runtime_root=runtime_root, registry_path=registry_path,
    )
    selection_command_with_args = (
        selection_template + (host_goal_turn_start_args(scheduler_execution_context) if turn_instance_id is None else "") + goal_ref_arg
        if selection_template
        else None
    )
    typed_quota_guard = (
        f"{command_prefix} --format json quota should-run --goal-id {goal_id}{scoped_cli_args}{scheduler_args}{goal_ref_arg}"
        if scheduler_args
        else "rerun the typed quota_guard from the current host packet"
    )
    turn_reentry_action = (
        None
        if selection_command_with_args
        else host_goal_turn_reentry_action(
            payload, settlement_plan, scheduler_execution_context, turn_instance_id, typed_quota_guard,
        )
    )
    quota_spend_action = build_quota_spend_action(
        goal_id, scoped_cli_args=scoped_cli_args, payload=payload, settlement_plan=settlement_plan,
        scheduler_execution_context=scheduler_execution_context, command_prefix=command_prefix,
    )
    capability_resolution_actions = build_capability_resolution_writeback_actions(
        payload.get("capability_gate"), goal_id=goal_id, agent_id=_optional_str(agent_identity.get("agent_id")),
    )
    if capability_reentry is None and not capability_reentry_resolved:
        capability_reentry = capability_reentry_adapter.build_runtime_capability_reentry_packet(
            payload, available_capabilities=available_capabilities,
            scheduler_execution_context=scheduler_execution_context,
            turn_instance_id=turn_instance_id, runtime_root=runtime_root,
        )
    raw_candidates = capability_reentry.get("candidates") if capability_reentry is not None else None
    capability_reentry_actions = (
        [str(c["command"]) for c in raw_candidates if isinstance(c, Mapping)]
        if isinstance(raw_candidates, list)
        else []
    )
    primary_due_monitor = _primary_due_monitor(payload, mode=mode)
    recovery = _as_mapping(payload.get("unsettled_host_turn_recovery"))
    override_actions: list[str] | None = None
    if mode == "unsettled_host_turn_recovery" or recovery.get("repair") == "execution_loss_closeout":
        override_actions = recovery_cli_actions(
            payload, command_prefix=command_prefix, goal_id=goal_id, lifecycle_actor_args=lifecycle_actor_args,
            typed_quota_guard=typed_quota_guard, turn_instance_id=turn_instance_id, lease_proof=recovery_lease_proof,
        )
    elif mode == "autonomous_replan":
        override_actions = build_autonomous_replan_cli_actions(
            payload, goal_id=goal_id, settlement_args=settlement_args, scoped_cli_args=scoped_cli_args,
            quota_spend_action=quota_spend_action, settlement_chain_ready=settlement_plan is not None,
            command_prefix=command_prefix, lifecycle_actor_args=lifecycle_actor_args, runtime_root=runtime_root,
            quota_guard_action=(
                f"{typed_quota_guard} --turn-instance-id {shlex.quote(turn_instance_id)}"
                if scheduler_args and turn_instance_id else None
            ),
            successor_closeout_guard=_render_replan_successor_closeout_guard(
                settlement_plan=settlement_plan, scheduler_args=scheduler_args, typed_quota_guard=typed_quota_guard,
            ),
        )
    pending_intent = _as_mapping(payload.get("pending_capability_intent"))
    selected_todo = _as_mapping(payload.get("selected_todo"))
    identity = _as_mapping((settlement_plan or {}).get("identity"))
    return {
        "mode": mode, "goal_id": goal_id, "command_prefix": command_prefix,
        "host_shell_command_prefix": host_shell_command_prefix,
        "scoped_cli_args": scoped_cli_args, "lifecycle_actor_args": lifecycle_actor_args,
        "settlement_args": settlement_args, "scheduler_args": scheduler_args,
        "goal_ref_arg": goal_ref_arg, "typed_quota_guard": typed_quota_guard,
        "turn_instance_id": turn_instance_id,
        "turn_instance_arg_concrete": turn_instance_arg(turn_instance_id) if turn_instance_id is not None else None,
        "turn_instance_arg_default": turn_instance_arg(),
        "result_hash_env_arg": required_environment_arg(AUXILIARY_MONITOR_RESULT_HASH_ENV),
        "heartbeat_turn_receipt_enabled": (
            bool(_optional_str(agent_identity.get("agent_id")))
            and scheduler_runtime_profile_for_execution_context(scheduler_execution_context)
            in APP_HEARTBEAT_SETTLEMENT_RUNTIME_PROFILES
        ),
        "turn_scoped_settlement_enabled": bool(_optional_str(agent_identity.get("agent_id"))),
        "selection_command_with_args": selection_command_with_args,
        "turn_reentry_action": turn_reentry_action,
        "pending_capability_intent_command": (
            protocol_action_text(pending_intent.get("command"), limit=1200)
            if mode == "governed_capability_intent" else None
        ),
        "quota_spend_action": quota_spend_action,
        "capability_resolution_actions": capability_resolution_actions,
        "capability_reentry_actions": capability_reentry_actions,
        "typed_writeback_command": settlement_step_command(settlement_plan, SettlementStepKind.DURABLE_WRITEBACK),
        "settlement_identity_todo_id": _optional_str(identity.get("todo_id")),
        "primary_due_monitor": (
            {"todo_id": primary_due_monitor.get("todo_id"), "target_key": primary_due_monitor.get("target_key")}
            if primary_due_monitor is not None else None
        ),
        "automation_prompt_upgrade": (
            dict(_as_mapping(payload.get("automation_prompt_upgrade")))
            if mode == "automation_prompt_upgrade" else None
        ),
        "task_orchestration_adaptive": _as_mapping(payload.get("task_orchestration_contract")).get("mode") == "adaptive",
        "agent_scope_frontier": (
            dict(_as_mapping(payload.get("agent_scope_frontier")))
            if mode == AgentScopeFrontierAction.SUCCESSOR_REPLAN_REQUIRED.value else None
        ),
        "blocked_successor_wait_observation_required": (
            _blocked_successor_wait_observation_required(payload)
            if mode == AgentScopeFrontierAction.AGENT_SCOPE_WAIT.value else False
        ),
        "workspace_guard_missing_task_repository": (
            workspace_guard_missing_task_repository(_as_mapping(payload.get("workspace_guard")))
            if mode == "agent_workspace_repair" else False
        ),
        "selected_todo_id": normalize_todo_id(selected_todo.get("todo_id")),
        "override_actions": override_actions,
    }


def interaction_next_cli_actions(
    payload: dict[str, object],
    *,
    mode: str,
    available_capabilities: object = None,
    scheduler_execution_context: _SchedulerExecutionContext = None,
    capability_reentry: Mapping[str, object] | None = None,
    capability_reentry_resolved: bool = False,
    settlement_plan: Mapping[str, object] | None = None,
    turn_instance_id: str | None = None,
    runtime_root: str | None = None,
    registry_path: str | None = None,
    recovery_lease_proof: Mapping[str, object] | None = None,
) -> list[str]:
    if unadmitted_action_selection(payload):
        return [_selection_recovery_command(
            payload, available_capabilities=available_capabilities,
            scheduler_execution_context=scheduler_execution_context,
            turn_instance_id=turn_instance_id, runtime_root=runtime_root,
            registry_path=registry_path,
        )]
    request = _build_cli_actions_request(
        payload,
        mode=mode,
        available_capabilities=available_capabilities,
        scheduler_execution_context=scheduler_execution_context,
        capability_reentry=capability_reentry,
        capability_reentry_resolved=capability_reentry_resolved,
        settlement_plan=settlement_plan,
        turn_instance_id=turn_instance_id,
        runtime_root=runtime_root,
        registry_path=registry_path,
        recovery_lease_proof=recovery_lease_proof,
    )
    result = effect_runtime_result("work_item.interaction_cli_actions.project", request)
    actions = result.get("next_cli_actions") if isinstance(result, dict) else None
    if not isinstance(actions, list) or any(not isinstance(item, str) for item in actions):
        raise RuntimeError("TypeScript interaction CLI actions projection is malformed")
    return actions


def _interaction_reads_and_arbitration(
    payload: dict[str, object], contract: Mapping[str, object], *,
    runtime_root: str | None, registry_path: str | None,
    agent_scope_frontier_actions: Collection[str],
) -> tuple[list[dict[str, object]], SchedulerArbitration]:
    """Transport source/admission facts to the existing typed interaction owner."""
    reads = payload.get("required_reads")
    summary = _as_mapping(payload.get("agent_todo_summary"))
    acceptance = _as_mapping(summary.get("goal_acceptance_contract"))
    replan = _as_mapping(payload.get("replan_action_packet"))
    selected = _as_mapping(payload.get("selected_todo"))
    orchestration = _as_mapping(payload.get("task_orchestration_contract"))
    agent_channel = _as_mapping(contract.get("agent_channel"))
    cli_channel = _as_mapping(contract.get("cli_channel"))
    user_channel = _as_mapping(contract.get("user_channel"))
    projection_params: dict[str, object] = {
        "arbitration_facts": _scheduler_arbitration_facts(contract, agent_scope_frontier_actions, payload=payload),
        "required_reads": [dict(item) for item in reads if isinstance(item, dict) and item.get("command")]
            if isinstance(reads, list) else [],
        "goal_id": payload.get("goal_id"),
        "goal_state_file": payload.get("goal_state_file"),
        "goal_acceptance_checks_present": configured_checks(acceptance) is not None,
        "goal_outcomes_present": bool(acceptance.get("outcome_requirements")),
        "goal_objective_present": bool(acceptance.get("goal_objective")),
        "selected_todo": {"todo_id": selected.get("todo_id")},
        "task_orchestration_contract": {field: orchestration.get(field)
            for field in ("schema_version", "mode", "primary_todo_id")},
        "should_run": payload.get("should_run") is True,
        "delivery_allowed": agent_channel.get("delivery_allowed") is True,
        "selection_required": cli_channel.get("selection_required") is True,
        "has_replan": bool(replan), "settlement_only": replan.get("settlement_only") is True,
        "effective_action": payload.get("effective_action"),
        "command_prefix": selection.render_cli_command_prefix(
            runtime_root=runtime_root or _optional_str(payload.get("runtime_root")),
            registry_path=registry_path or _optional_str(payload.get("registry"))),
    }
    recommendation = payload.get("heartbeat_recommendation")
    if isinstance(recommendation, dict) and (
        "command" in recommendation or recommendation.get("source") == "interaction_contract"
    ):
        # Transport configured-command compatibility guidance and its readback.
        # The existing typed quota projection uses interaction admission.

        projection_params.update({
            "heartbeat_recommendation": recommendation,
            "primary_action": agent_channel.get("primary_action"),
            "notify": user_channel.get("notify"),
            "spend_policy": cli_channel.get("spend_policy"),
        })
    # With at most three generated reads and shell-quote expansion, replies fit
    # 16B + 8 KiB for B ASCII JSON bytes; 64 KiB inputs stay below the 2 MiB frame cap.
    try:
        large_local_snapshot = len(json.dumps(projection_params, ensure_ascii=True, separators=(",", ":")).encode()) > 64 * 1024
    except (TypeError, ValueError, RecursionError, OverflowError):
        large_local_snapshot = True
    result = effect_runtime_result(
        "work_item.interaction_reads.project", projection_params, large_local_snapshot=large_local_snapshot,
    )
    projected = result.get("required_reads")
    if not isinstance(projected, list) or any(
        not isinstance(item, dict) or not item.get("command") for item in projected
    ):
        raise RuntimeError("TypeScript interaction required reads are malformed")
    if "heartbeat_recommendation" in result:
        guidance = result["heartbeat_recommendation"]
        if not isinstance(guidance, dict):
            raise RuntimeError("TypeScript interaction heartbeat guidance is malformed")
        payload["heartbeat_recommendation"] = guidance
    return cast(list[dict[str, object]], projected), SchedulerArbitration.from_projection(result.get("arbitration"))


def _blocked_priority_fallback_user_reason(payload: Mapping[str, object]) -> str | None:
    fallback = _as_mapping(payload.get("blocked_priority_fallback"))
    if not fallback:
        return None
    if (
        fallback.get("requires_user_action") is not True
        and fallback.get("notify_user") is not True
    ):
        return None
    # The typed notice carries what #4381 asks the owner to be told — the task,
    # the concrete cause, the impact, who can resolve it, the recovery
    # condition and the next action — and it takes precedence over the generic
    # fallback prose. The rendering lives with the notice contract.
    return blocked_priority_fallback_owner_reason(fallback)


def _interaction_user_reason(payload: Mapping[str, object]) -> object:
    return (
        (_as_mapping(payload.get("stall_self_repair")).get("reason")
         if _user_gate_scope_projection_repair_active(payload) else None)
        or (_as_mapping(payload.get("user_gate_notification_cooldown")).get("reason")
            if _user_gate_notification_suppressed(payload) else None)
        or payload.get("open_todo_notify_reason")
        or payload.get("gate_prompt")
        or payload.get("operator_question")
        or _blocked_priority_fallback_user_reason(payload)
        or _as_mapping(payload.get("scoped_user_gate_fallback")).get("reason")
        or ("open user todo requires user-visible follow-up while independent agent work may continue"
            if user_channel_action_todo_actions(payload.get("user_todo_summary")) else None)
        or ("open non-blocking user action should be surfaced while independent agent work continues"
            if user_channel_notice_todo_actions(payload.get("user_todo_summary")) else None)
        or _as_mapping(payload.get("agent_scope_frontier")).get("reason")
        or _as_mapping(payload.get("capability_gate")).get("reason")
    )


def _build_interaction_agent_channel(
    payload: dict[str, object],
    *,
    mode: str,
    must_attempt: bool,
    delivery_allowed: bool,
    quiet_noop_allowed: bool,
    primary_action: str | None,
    capability_reentry: Mapping[str, object] | None = None,
) -> dict[str, object]:
    channel: dict[str, object] = {
        "must_attempt": must_attempt,
        "delivery_allowed": delivery_allowed,
        "quiet_noop_allowed": quiet_noop_allowed,
    }
    channel.update(build_primary_action_projection(payload, mode=mode, primary_action=primary_action))
    work_lane = _as_mapping(payload.get("work_lane_contract"))
    if isinstance(work_lane.get("auxiliary_monitor_poll"), Mapping):
        channel["auxiliary_monitor_poll"] = dict(
            _as_mapping(work_lane.get("auxiliary_monitor_poll"))
        )
    if isinstance(payload.get("action_portfolio"), dict):
        channel["action_portfolio_ref"] = "$.action_portfolio"
    selection.apply_action_selection_agent_gate(channel, payload)
    if capability_reentry is not None:
        capability_reentry_adapter.apply_agent_channel_projection(
            channel,
            capability_reentry,
            selection_required=selection.action_portfolio_requires_explicit_selection(payload),
        )
    if _blocked_successor_wait_observation_required(payload):
        channel["primary_action"] = (
            "record one no-spend blocked-successor wait observation, rerun quota, "
            "then replan after the second unchanged frontier"
        )
    return channel


def _build_interaction_user_channel(
    payload: dict[str, object],
    heartbeat_recommendation: Mapping[str, object],
    *,
    user_required: bool,
) -> dict[str, object]:
    actions = projected_user_channel_actions(payload, limit=3)
    notification_suppressed = _user_gate_notification_suppressed(payload)
    non_blocking_notice = bool(
        not user_required
        and not notification_suppressed
        and user_channel_notice_todo_actions(payload.get("user_todo_summary"), limit=3)
    )
    notify = heartbeat_recommendation.get("notify", "DONT_NOTIFY")
    if user_required or non_blocking_notice:
        notify = "NOTIFY"
    if notification_suppressed or _user_gate_scope_projection_repair_active(payload):
        notify = "DONT_NOTIFY"
    channel: dict[str, object] = {
        "action_required": user_required,
        "notify": notify,
    }
    if actions:
        channel["max_items"] = 3
        channel["actions"] = actions
    if non_blocking_notice:
        channel["non_blocking"] = True
    reason = _interaction_user_reason(payload)
    if reason:
        channel["reason"] = reason
    return channel


def _project_interaction_cli_channel(
    payload: Mapping[str, object],
    execution_obligation: Mapping[str, object],
    heartbeat_recommendation: Mapping[str, object],
    *,
    mode: str,
    selection_recovery_required: bool,
    turn_binding_required: bool,
    user_channel: Mapping[str, object],
    agent_channel: Mapping[str, object],
    available_capabilities: object = None,
    scheduler_execution_context: _SchedulerExecutionContext = None,
    capability_reentry: Mapping[str, object] | None = None,
    turn_instance_id: str | None = None,
    runtime_root: str | None = None,
    registry_path: str | None = None,
    recovery_lease_proof: Mapping[str, object] | None = None,
) -> tuple[dict[str, object], dict[str, object] | None, dict[str, object] | None]:
    """Transport bounded CLI-channel facts; TypeScript owns channel projection."""
    checkpoint_command = _as_mapping(payload.get("settlement_progress")).get("checkpoint_context_command")
    settlement_plan: dict[str, object] | None = None
    replan_settlement_contract: dict[str, object] | None = None
    if isinstance(checkpoint_command, str):
        request: dict[str, object] = {"mode": mode, "checkpoint_context_command": checkpoint_command}
    elif selection_recovery_required:
        request = {
            "mode": mode,
            "selection_recovery_cli_channel": selection.action_selection_recovery_cli_channel(
                _selection_recovery_command(
                    payload, available_capabilities=available_capabilities,
                    scheduler_execution_context=scheduler_execution_context,
                    turn_instance_id=turn_instance_id, runtime_root=runtime_root, registry_path=registry_path,
                )
            ),
        }
    else:
        settlement_plan, replan_settlement_contract = _turn_scoped_cli_settlement_context(
            payload, available_capabilities=available_capabilities,
            scheduler_execution_context=scheduler_execution_context,
            turn_instance_id=turn_instance_id, runtime_root=runtime_root, registry_path=registry_path,
        )
        request = _build_cli_actions_request(
            payload, mode=mode, available_capabilities=available_capabilities,
            scheduler_execution_context=scheduler_execution_context, capability_reentry=capability_reentry,
            capability_reentry_resolved=True, settlement_plan=settlement_plan, turn_instance_id=turn_instance_id,
            runtime_root=runtime_root, registry_path=registry_path, recovery_lease_proof=recovery_lease_proof,
        )
        auxiliary_monitor = _as_mapping(payload.get("work_lane_contract")).get("auxiliary_monitor_poll")
        replan_binding = replan_settlement_contract.get("settlement_binding") if isinstance(replan_settlement_contract, Mapping) else None
        portfolio = payload.get("action_portfolio")
        policy = portfolio.get("selection_policy") if isinstance(portfolio, Mapping) else None
        safe_turn_id = str(turn_instance_id or "").strip()
        request.update({
            "has_todo_lifecycle_settlement_obligation": todo_lifecycle_settlement_obligation(payload) is not None,
            "explicit_selection_required": selection.action_portfolio_requires_explicit_selection(payload),
            "fallback_spend_policy": execution_obligation.get("spend_policy") or heartbeat_recommendation.get("spend_policy"),
            "has_settlement_plan": settlement_plan is not None,
            "has_replan_settlement_contract": replan_settlement_contract is not None,
            "has_open_user_gate_todos": bool(open_user_gate_todo_items(_optional_dict(payload.get("user_todo_summary")))),
            "auxiliary_monitor": dict(auxiliary_monitor) if isinstance(auxiliary_monitor, Mapping) else None,
            "auxiliary_monitor_selected_todo_id": (
                normalize_todo_id(auxiliary_monitor.get("selected_todo_id")) if isinstance(auxiliary_monitor, Mapping) else None
            ),
            "auxiliary_monitor_receipt_binding_required": (
                isinstance(policy, Mapping) and policy.get("requires_explicit_turn_binding") is True
            ),
            "auxiliary_turn_instance_arg": turn_instance_arg(safe_turn_id) if safe_turn_id else None,
            "replan_binding_kind": replan_binding.get("kind") if isinstance(replan_binding, Mapping) else None,
            "requires_user_action": payload.get("requires_user_action") is True,
            "has_selected_todo_id": bool(_as_mapping(payload.get("selected_todo")).get("todo_id")),
            "delivery_workspace_refresh_hint": delivery_workspace_refresh_hint(
                dict(_as_mapping(payload.get("delivery_workspace_isolation")))
            ),
        })

    preparation = payload.get("execution_preparation")
    post_writeback_actions = _as_mapping(payload.get("goal_boundary")).get("post_writeback_actions")
    vision_wait_state = _as_mapping(payload.get("vision_wait_state"))
    request.update({
        "turn_binding_required": turn_binding_required,
        "user_channel_flags": {
            "action_required": user_channel.get("action_required") is True,
            "non_gating_notice": user_channel.get("non_gating_notice") is True,
            "notify": user_channel.get("notify"),
        },
        "agent_channel_flags": {
            "must_attempt": agent_channel.get("must_attempt") is True,
            "delivery_allowed": agent_channel.get("delivery_allowed") is True,
            "quiet_noop_allowed": agent_channel.get("quiet_noop_allowed") is True,
        },
        "has_blocked_priority_fallback": bool(payload.get("blocked_priority_fallback")),
        "execution_preparation_present": isinstance(preparation, Mapping),
        "execution_preparation_state": preparation.get("state") if isinstance(preparation, Mapping) else None,
        "post_writeback_actions": list(post_writeback_actions) if isinstance(post_writeback_actions, list) else None,
        "vision_wait_state": (
            {k: vision_wait_state.get(k) for k in ("state", "reason_code", "selected_todo_id", "resume_when")}
            | {"automatic_resume": vision_wait_state.get("automatic_resume") is True}
            if vision_wait_state.get("state") == "waiting"
            else None
        ),
    })

    result = effect_runtime_result("work_item.interaction_cli_channel.project", request)
    channel = result.get("cli_channel") if isinstance(result, dict) else None
    if not isinstance(channel, dict):
        raise RuntimeError("TypeScript interaction CLI channel projection is malformed")
    if result.get("apply_post_gates") is True:
        selection.apply_action_selection_cli_gate(channel, payload)
        if result.get("attach_settlement_plan") is True and settlement_plan is not None:
            channel["settlement_plan"] = settlement_plan
        if result.get("attach_quota_spend_source") is True and settlement_plan is not None:
            channel["quota_spend_source"] = quota_spend_source_for_execution_context(scheduler_execution_context)
        if result.get("attach_replan_settlement_contract") is True and settlement_plan is not None and replan_settlement_contract is not None:
            channel["replan_settlement_contract"] = replan_settlement_contract
        if capability_reentry is not None:
            capability_reentry_adapter.apply_cli_channel_projection(
                channel, capability_reentry, selection_required=selection.action_portfolio_requires_explicit_selection(payload),
            )
    response_plan = result.get("response_plan")
    fallback_policy = result.get("fallback_policy")
    return (
        cast(dict[str, object], channel),
        cast(dict[str, object], response_plan) if isinstance(response_plan, dict) else None,
        cast(dict[str, object], fallback_policy) if isinstance(fallback_policy, dict) else None,
    )


def _attach_interaction_vision_continuation_audit(
    agent_channel: dict[str, object],
    cli_channel: dict[str, object],
    payload: Mapping[str, object],
) -> None:
    vision_continuation_audit = _as_mapping(payload.get("vision_continuation_audit"))
    if not vision_continuation_audit.get("required"):
        return
    agent_channel["vision_continuation_audit"] = vision_continuation_audit
    cli_channel["vision_continuation_audit"] = cli_vision_audit_view(vision_continuation_audit)


@effect_runtime_request_scope()
def unadmitted_action_selection(payload: dict[str, object]) -> bool:
    """Use the same current-obligation facts as interaction and CLI preflight."""
    qualification = payload.get("action_selection_qualification")
    if not isinstance(qualification, Mapping):
        return False
    user_required = False if payload.get("agent_work_mode") == "monitor_only" else user_channel_action_required(payload)
    decision = _project_interaction_execution(
        payload,
        user_required=user_required,
        blocked_successor_wait_observation=_blocked_successor_wait_observation_required(payload),
        agent_scope_frontier_actions=[action.value for action in AgentScopeFrontierAction],
    )
    return selection.action_selection_needs_recovery(
        payload,
        agent_must_attempt=decision["must_attempt"],
        agent_delivery_allowed=decision["delivery_allowed"],
    )


@effect_runtime_request_scope()
def _build_interaction_contract_projection(
    payload: dict[str, object],
    *,
    agent_scope_frontier_actions: Collection[str],
    available_capabilities: object = None,
    scheduler_execution_context: _SchedulerExecutionContext = None,
    turn_instance_id: str | None = None,
    runtime_root: str | None = None,
    registry_path: str | None = None,
    recovery_lease_proof: Mapping[str, object] | None = None,
) -> tuple[InteractionContractPacket, SchedulerArbitration]:
    execution_obligation = _as_mapping(payload.get("execution_obligation"))
    heartbeat_recommendation = _as_mapping(payload.get("heartbeat_recommendation"))
    monitor_only = payload.get("agent_work_mode") == "monitor_only"
    user_required = False if monitor_only else user_channel_action_required(payload)
    decision = _project_interaction_execution(
        payload,
        user_required=user_required,
        blocked_successor_wait_observation=_blocked_successor_wait_observation_required(payload),
        agent_scope_frontier_actions=agent_scope_frontier_actions,
        include_primary_action=True,
    )
    mode = decision["mode"]
    must_attempt = decision["must_attempt"]
    delivery_allowed = decision["delivery_allowed"]
    quiet_noop_allowed = decision["quiet_noop_allowed"]
    selection_recovery_required = selection.action_selection_needs_recovery(
        payload, agent_must_attempt=must_attempt, agent_delivery_allowed=delivery_allowed,
    )
    turn_binding_required = (
        must_attempt
        and not selection_recovery_required
        and not selection.action_portfolio_requires_explicit_selection(payload)
        # External Turn planning has its own launch and settlement gates.
        and not resolve_scheduler_execution_context(scheduler_execution_context).turn_driver_owned
        and host_goal_turn_reentry_required(
            payload, scheduler_execution_context, turn_instance_id,
        )
    )
    capability_reentry = capability_reentry_adapter.build_runtime_capability_reentry_packet(
        payload,
        available_capabilities=available_capabilities,
        scheduler_execution_context=scheduler_execution_context,
        turn_instance_id=turn_instance_id,
        runtime_root=runtime_root,
    )

    user_channel: dict[str, object] = (
        {
            "action_required": False,
            "notify": "DONT_NOTIFY",
            "reason": payload.get("reason"),
        }
        if monitor_only
        else _build_interaction_user_channel(
            payload,
            heartbeat_recommendation,
            user_required=user_required,
        )
    )
    agent_channel: dict[str, object] = (
        {
            "must_attempt": False, "delivery_allowed": False,
            "quiet_noop_allowed": quiet_noop_allowed,
            "primary_action": _selection_recovery_command(
                payload, available_capabilities=available_capabilities,
                scheduler_execution_context=scheduler_execution_context,
                turn_instance_id=turn_instance_id, runtime_root=runtime_root,
                registry_path=registry_path,
            ),
        }
        if selection_recovery_required
        else _build_interaction_agent_channel(
            payload,
            mode=mode,
            must_attempt=must_attempt,
            delivery_allowed=delivery_allowed,
            quiet_noop_allowed=quiet_noop_allowed,
            primary_action=decision["primary_action"],
            capability_reentry=capability_reentry,
        )
    )
    retry_wait = execution_obligation.get("wait")
    if execution_obligation.get("kind") == EffectiveAction.BLOCKED_WAIT.value and isinstance(retry_wait, dict):
        agent_channel["wait"] = retry_wait
        agent_channel["primary_action"] = execution_obligation["reason"]
        user_channel["non_gating_notice"] = True
    cli_channel, response_plan, fallback_policy = _project_interaction_cli_channel(
        payload,
        execution_obligation,
        heartbeat_recommendation,
        mode=mode,
        selection_recovery_required=selection_recovery_required,
        turn_binding_required=turn_binding_required,
        user_channel=user_channel,
        agent_channel=agent_channel,
        available_capabilities=available_capabilities,
        scheduler_execution_context=scheduler_execution_context,
        capability_reentry=capability_reentry,
        turn_instance_id=turn_instance_id,
        runtime_root=runtime_root,
        registry_path=registry_path,
        recovery_lease_proof=recovery_lease_proof,
    )
    contract: dict[str, object] = {
        "schema_version": INTERACTION_CONTRACT_SCHEMA_VERSION,
        "mode": mode,
        "user_channel": user_channel,
        "agent_channel": agent_channel,
        "cli_channel": cli_channel,
    }
    if turn_binding_required:
        agent_channel["delivery_allowed"] = False
        agent_channel["primary_action"] = cast(list[str], cli_channel["next_cli_actions"])[0]
        agent_channel.pop("next_task_action", None)
    else:
        attach_interaction_execution_preparation(contract, payload)
    if response_plan is not None:
        contract["response_plan"] = response_plan
    required_reads, arbitration = _interaction_reads_and_arbitration(
        payload, contract, runtime_root=runtime_root, registry_path=registry_path,
        agent_scope_frontier_actions=agent_scope_frontier_actions)
    # One execution-fact carrier; CLI actions do not duplicate agent reads.
    agent_channel["required_reads"] = required_reads
    _attach_interaction_vision_continuation_audit(agent_channel, cli_channel, payload)
    vision_wait_state = _as_mapping(payload.get("vision_wait_state"))
    if vision_wait_state.get("state") == "waiting":
        agent_channel["vision_wait_state"] = vision_wait_state
    if fallback_policy is not None:
        contract["fallback_policy"] = fallback_policy
    return cast(InteractionContractPacket, contract), arbitration


def build_interaction_contract(
    payload: dict[str, object],
    *,
    available_capabilities: object = None,
    scheduler_execution_context: _SchedulerExecutionContext = None,
    turn_instance_id: str | None = None,
    runtime_root: str | None = None,
    registry_path: str | None = None,
) -> InteractionContractPacket:
    contract, _arbitration = _build_interaction_contract_projection(
        payload, agent_scope_frontier_actions=[action.value for action in AgentScopeFrontierAction],
        available_capabilities=available_capabilities, scheduler_execution_context=scheduler_execution_context,
        turn_instance_id=turn_instance_id, runtime_root=runtime_root, registry_path=registry_path,
    )
    return contract


def operator_inbox_material_review_lane_fields(payload: Mapping[str, object] | None) -> tuple[str, int]:
    """Read canonical material_review_page_ref and bounded drain_limit from a decision or contract."""
    if not isinstance(payload, Mapping):
        return "", 20
    lane = payload.get("work_lane_contract")
    if not isinstance(lane, Mapping):
        work_contract = payload.get("work_contract")
        lane = work_contract.get("work_lane_contract") if isinstance(work_contract, Mapping) else None
    if not isinstance(lane, Mapping):
        return "", 20
    page_ref = str(lane.get("material_review_page_ref") or "").strip()
    raw_limit = lane.get("drain_limit")
    drain_limit = max(1, min(int(raw_limit) if isinstance(raw_limit, int) else 20, 100))
    return page_ref, drain_limit
