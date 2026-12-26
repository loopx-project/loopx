"""Compose configured capability registrations outside the control plane."""

from __future__ import annotations

from collections.abc import Mapping
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ..control_plane.capability_hooks import TurnContextHookRegistration
    from ..control_plane.turn_driver.post_settlement import (
        PostSettlement,
        PostSettlementHookRegistration,
    )

_LAZY_IMPORTS: dict[str, tuple[str, str]] = {
    "TurnContextHookRegistration": ("loopx.control_plane.capability_hooks", "TurnContextHookRegistration"),
    "dispatch_turn_context_hooks": ("loopx.control_plane.capability_hooks", "dispatch_turn_context_hooks"),
    "PostSettlement": ("loopx.control_plane.turn_driver.post_settlement", "PostSettlement"),
    "PostSettlementHookRegistration": (
        "loopx.control_plane.turn_driver.post_settlement",
        "PostSettlementHookRegistration",
    ),
    "registered_post_settlement": ("loopx.control_plane.turn_driver.post_settlement", "registered_post_settlement"),
    "resolve_status_projection_cache_runtime_root": (
        "loopx.control_plane.runtime.status_projection_cache",
        "resolve_status_projection_cache_runtime_root",
    ),
    "anti_entropy_context_registration": (
        "loopx.capabilities.anti_entropy.turn_context",
        "anti_entropy_context_registration",
    ),
    "resolve_context_strategy_config": (
        "loopx.capabilities.context_strategy",
        "resolve_context_strategy_config",
    ),
    "memory_context_registration": ("loopx.capabilities.reward_memory.turn_hooks", "memory_context_registration"),
    "memory_settlement_registration": (
        "loopx.capabilities.reward_memory.turn_hooks",
        "memory_settlement_registration",
    ),
    "read_turn_goal_policy": ("loopx.capabilities.turn_execution_config", "read_turn_goal_policy"),
    "resolve_turn_execution_config_for_goal": (
        "loopx.capabilities.turn_execution_config",
        "resolve_turn_execution_config_for_goal",
    ),
}


def _resolve(name: str) -> Any:
    if name in globals():
        return globals()[name]
    target = _LAZY_IMPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    return getattr(import_module(module_name), attr_name)


def __getattr__(name: str) -> Any:
    return _resolve(name)


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_LAZY_IMPORTS))


def _resolve_hook_configs(
    registry_path: Path, goal_id: str, decision: Mapping[str, Any] | None,
    strategy: Mapping[str, Any] | None, research: Mapping[str, Any] | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Resolve missing hook settings from one policy read per phase."""
    if isinstance(strategy, Mapping) and isinstance(research, Mapping):
        return dict(strategy), dict(research)
    policy = _resolve("read_turn_goal_policy")(registry_path, goal_id)
    if not isinstance(strategy, Mapping):
        strategy = _resolve("resolve_context_strategy_config")(
            goal_policy=policy or {}, decision=decision if policy is not None else None,
        )
    if not isinstance(research, Mapping):
        research = _resolve("resolve_turn_execution_config_for_goal")(goal_policy=policy or {}).get("research_mode")
    return dict(strategy), dict(research) if isinstance(research, Mapping) else {}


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
    resolved_strategy, resolved_research = _resolve_hook_configs(
        registry_path, goal_id, decision, context_strategy_config, research_mode_config,
    )
    memory = _resolve("memory_context_registration")(
        payload,
        registry_path=registry_path,
        goal_id=goal_id,
        agent_id=agent_id,
        decision=decision,
        turn_instance_id=turn_instance_id,
    )
    anti_entropy = _resolve("anti_entropy_context_registration")(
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
    if resolved_strategy.get("mode") == "auto" or resolved_research.get("enabled") is True:
        resolved_runtime_root = (
            runtime_root
            if runtime_root is not None
            else _resolve("resolve_status_projection_cache_runtime_root")(
                registry_path=registry_path, runtime_root_override=None,
            )
        )
    if resolved_strategy.get("mode") == "auto" and resolved_runtime_root is not None:
        from .context_strategy import context_strategy_turn_registration

        context_strategy = context_strategy_turn_registration(
            payload,
            runtime_root=resolved_runtime_root,
            goal_id=goal_id,
            agent_id=agent_id,
            strategy_config=resolved_strategy,
        )
        if context_strategy.readback_slots:
            registrations.append(context_strategy)
    if resolved_research.get("enabled") is True and resolved_runtime_root is not None:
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
    _resolve("dispatch_turn_context_hooks")(payload, tuple(registrations))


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
    contract = payload.get("work_contract")
    resolved_strategy, resolved_research = _resolve_hook_configs(
        registry_path, goal_id, contract if isinstance(contract, Mapping) else None,
        context_strategy_config, research_mode_config,
    )
    registrations: list[PostSettlementHookRegistration] = []
    memory_reg = _resolve("memory_settlement_registration")(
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
    if resolved_strategy.get("mode") == "auto" or resolved_research.get("enabled") is True:
        resolved_runtime_root = (
            runtime_root
            if runtime_root is not None
            else _resolve("resolve_status_projection_cache_runtime_root")(
                registry_path=registry_path, runtime_root_override=None,
            )
        )
    if resolved_strategy.get("mode") == "auto" and resolved_runtime_root is not None:
        from .context_strategy import context_strategy_settlement_registration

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
    if resolved_research.get("enabled") is True and resolved_runtime_root is not None:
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
    return _resolve("registered_post_settlement")(tuple(registrations))
