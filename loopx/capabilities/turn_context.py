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
) -> None:
    resolved_strategy = (
        dict(context_strategy_config)
        if isinstance(context_strategy_config, Mapping)
        else resolve_context_strategy_config(
            registry_path=registry_path, goal_id=goal_id, decision=decision,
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
    if resolved_strategy.get("mode") == "auto":
        resolved_runtime_root = (
            runtime_root
            if runtime_root is not None
            else resolve_status_projection_cache_runtime_root(
                registry_path=registry_path, runtime_root_override=None,
            )
        )
        context_strategy = context_strategy_turn_registration(
            payload,
            runtime_root=resolved_runtime_root,
            goal_id=goal_id,
            agent_id=agent_id,
            strategy_config=resolved_strategy,
        )
        if context_strategy.readback_slots:
            registrations.append(context_strategy)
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
    registrations: list[PostSettlementHookRegistration] = []
    memory_reg = memory_settlement_registration(
        payload,
        registry_path=registry_path,
        goal_id=goal_id,
        agent_id=agent_id,
    )
    if memory_reg is not None:
        registrations.append(memory_reg)
    if resolved_strategy.get("mode") == "auto":
        resolved_runtime_root = (
            runtime_root
            if runtime_root is not None
            else resolve_status_projection_cache_runtime_root(
                registry_path=registry_path, runtime_root_override=None,
            )
        )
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
    return registered_post_settlement(tuple(registrations))
