"""Compose configured capability registrations outside the control plane."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..control_plane.capability_hooks import (
    TurnContextHookRegistration,
    dispatch_turn_context_hooks,
)
from ..control_plane.turn_driver.post_settlement import (
    PostSettlement,
    PostSettlementHookRegistration,
    registered_post_settlement,
)
from ..control_plane.runtime.status_projection_cache import (
    resolve_status_projection_cache_runtime_root,
)
from .anti_entropy.turn_context import anti_entropy_context_registration
from .context_strategy.turn_hooks import (
    context_strategy_settlement_registration,
    context_strategy_turn_registration,
    resolve_context_strategy_config,
)
from .reward_memory.turn_hooks import (
    memory_context_registration,
    memory_settlement_registration,
)
from .turn_execution_config import resolve_turn_execution_config_for_goal


def attach_turn_context(
    payload: dict[str, Any],
    *,
    registry_path: Path,
    goal_id: str,
    agent_id: str,
    decision: Mapping[str, Any],
    turn_instance_id: str,
    runtime_root: Path | None = None,
    context_strategy_config: Mapping[str, Any] | None = None,
    research_mode_config: Mapping[str, Any] | None = None,
    turn_memory_enabled: bool | None = None,
    managed_operator_context: Mapping[str, Any] | None = None,
) -> None:
    resolved_strategy = (
        dict(context_strategy_config)
        if isinstance(context_strategy_config, Mapping)
        else resolve_context_strategy_config(
            registry_path=registry_path, goal_id=goal_id, decision=decision,
        )
    )
    resolved_research = (
        dict(research_mode_config)
        if isinstance(research_mode_config, Mapping)
        else (
            resolve_turn_execution_config_for_goal(
                registry_path=registry_path, goal_id=goal_id,
            ).get("research_mode")
            or {}
        )
    )
    memory = memory_context_registration(
        payload,
        registry_path=registry_path,
        goal_id=goal_id,
        agent_id=agent_id,
        decision=decision,
        turn_instance_id=turn_instance_id,
    )
    anti_entropy = anti_entropy_context_registration(
        payload,
        registry_path=registry_path,
        goal_id=goal_id,
        agent_id=agent_id,
        decision=decision,
        turn_instance_id=turn_instance_id,
    )
    registrations: list[TurnContextHookRegistration] = [memory]
    if anti_entropy.readback_slots:
        registrations.append(anti_entropy)
    if runtime_root is not None and turn_memory_enabled is not False:
        from .turn_memory.hooks import turn_memory_context_registration

        tm_hook = turn_memory_context_registration(
            registry_path=registry_path,
            turn_instance_id=turn_instance_id,
            runtime_root=runtime_root,
            goal_id=goal_id,
            agent_id=agent_id,
            decision=decision,
        )
        if tm_hook is not None:
            registrations.append(tm_hook)
    if isinstance(managed_operator_context, Mapping):
        from .managed_operator_config import managed_operator_turn_context_registration

        managed_hook = managed_operator_turn_context_registration(managed_operator_context)
        if managed_hook is not None:
            registrations.append(managed_hook)
    resolved_runtime_root: Path | None = None
    if resolved_strategy.get("mode") == "auto" or (
        isinstance(resolved_research, Mapping) and resolved_research.get("enabled") is True
    ):
        resolved_runtime_root = (
            runtime_root
            if runtime_root is not None
            else resolve_status_projection_cache_runtime_root(
                registry_path=registry_path, runtime_root_override=None,
            )
        )
    if resolved_strategy.get("mode") == "auto" and resolved_runtime_root is not None:
        context_strategy = context_strategy_turn_registration(
            payload,
            runtime_root=resolved_runtime_root,
            goal_id=goal_id,
            agent_id=agent_id,
            strategy_config=resolved_strategy,
        )
        if context_strategy.readback_slots:
            registrations.append(context_strategy)
    if (
        isinstance(resolved_research, Mapping)
        and resolved_research.get("enabled") is True
        and resolved_runtime_root is not None
    ):
        from .explore.turn_research_hooks import research_mode_turn_registration

        research_hook = research_mode_turn_registration(
            payload,
            runtime_root=resolved_runtime_root,
            goal_id=goal_id,
            agent_id=agent_id,
            research_mode_config=resolved_research,
        )
        if research_hook.readback_slots:
            registrations.append(research_hook)
    dispatch_turn_context_hooks(payload, tuple(registrations))


def configured_post_settlement(
    payload: Mapping[str, Any],
    *,
    registry_path: Path,
    goal_id: str,
    agent_id: str,
    runtime_root: Path | None = None,
    project: Path | None = None,
    context_strategy_config: Mapping[str, Any] | None = None,
    research_mode_config: Mapping[str, Any] | None = None,
    turn_memory_enabled: bool | None = None,
) -> PostSettlement | None:
    resolved_strategy = (
        dict(context_strategy_config)
        if isinstance(context_strategy_config, Mapping)
        else resolve_context_strategy_config(
            registry_path=registry_path,
            goal_id=goal_id,
            decision=payload.get("work_contract") if isinstance(payload.get("work_contract"), Mapping) else None,
        )
    )
    resolved_research = (
        dict(research_mode_config)
        if isinstance(research_mode_config, Mapping)
        else (
            resolve_turn_execution_config_for_goal(
                registry_path=registry_path, goal_id=goal_id,
            ).get("research_mode")
            or {}
        )
    )
    registrations: list[PostSettlementHookRegistration] = []
    memory_reg = memory_settlement_registration(
        payload,
        registry_path=registry_path,
        goal_id=goal_id,
        agent_id=agent_id,
    )
    if memory_reg is not None:
        registrations.append(memory_reg)
    if runtime_root is not None and turn_memory_enabled is not False:
        from .turn_memory.hooks import turn_memory_settlement_registration

        tm_reg = turn_memory_settlement_registration(
            registry_path=registry_path,
            runtime_root=runtime_root,
            goal_id=goal_id,
            agent_id=agent_id,
        )
        if tm_reg is not None:
            registrations.append(tm_reg)
    resolved_runtime_root: Path | None = None
    if resolved_strategy.get("mode") == "auto" or (
        isinstance(resolved_research, Mapping) and resolved_research.get("enabled") is True
    ):
        resolved_runtime_root = (
            runtime_root
            if runtime_root is not None
            else resolve_status_projection_cache_runtime_root(
                registry_path=registry_path, runtime_root_override=None,
            )
        )
    if resolved_strategy.get("mode") == "auto" and resolved_runtime_root is not None:
        strategy_reg = context_strategy_settlement_registration(
            payload,
            runtime_root=resolved_runtime_root,
            goal_id=goal_id,
            agent_id=agent_id,
            project=project,
            strategy_config=resolved_strategy,
        )
        if strategy_reg is not None:
            registrations.append(strategy_reg)
    if (
        isinstance(resolved_research, Mapping)
        and resolved_research.get("enabled") is True
        and resolved_runtime_root is not None
    ):
        from .explore.turn_research_hooks import research_mode_settlement_registration

        research_reg = research_mode_settlement_registration(
            payload,
            runtime_root=resolved_runtime_root,
            goal_id=goal_id,
            agent_id=agent_id,
            project=project,
            research_mode_config=resolved_research,
        )
        if research_reg is not None:
            registrations.append(research_reg)
    return registered_post_settlement(tuple(registrations))
