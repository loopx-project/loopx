"""Context-strategy configuration; execution loads when explicitly selected."""
from __future__ import annotations

from collections.abc import Mapping
from importlib import import_module
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..turn_execution_config import read_turn_goal_policy

if TYPE_CHECKING:
    from .turn_hooks import (
        context_strategy_settlement_registration,
        context_strategy_turn_registration,
        prepare_planned_iteration_context_for_strategy,
        read_context_strategy_state,
        record_candidate_session_binding_for_epoch_reset,
        restore_session_binding_on_unsettled_epoch_reset,
        verify_staged_handoff_provenance,
    )

CONTEXT_STRATEGY_MODES = ("off", "auto")
HOST_CONTEXT_STRATEGY_PROPOSAL_JSON_MAX_CHARS = 2_400


def _as_dict(value: Any) -> dict[str, Any]:
    return {str(k): v for k, v in value.items()} if isinstance(value, Mapping) else {}


def resolve_context_strategy_config(
    *,
    cli_mode: str | None = None,
    cli_json: Mapping[str, Any] | None = None,
    registry_path: Path | None = None,
    goal_id: str | None = None,
    goal_policy: Mapping[str, Any] | None = None,
    decision: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve effective context-strategy mode, honoring explicit ``off`` overrides."""
    if cli_mode is not None and cli_mode not in CONTEXT_STRATEGY_MODES:
        raise ValueError(f"context_strategy_mode must be one of {CONTEXT_STRATEGY_MODES}")
    cfg_json = _as_dict(cli_json)
    if cfg_json:
        json_mode = cfg_json.get("mode")
        if json_mode is not None and json_mode not in CONTEXT_STRATEGY_MODES:
            raise ValueError(f"context_strategy.mode must be one of {CONTEXT_STRATEGY_MODES}")
        if cli_mode == "off" or json_mode == "off" or cfg_json.get("enabled") is False:
            return {"mode": "off", "enabled": False}
        if cli_mode == "auto" or json_mode == "auto" or cfg_json.get("enabled") is True:
            return {**cfg_json, "mode": "auto", "enabled": True}

    if cli_mode == "off":
        return {"mode": "off", "enabled": False}
    if cli_mode == "auto":
        return {"mode": "auto", "enabled": True}

    policy = goal_policy if goal_policy is not None else read_turn_goal_policy(registry_path, goal_id)
    if policy is None:
        return {"mode": "off", "enabled": False}
    goal_cs = _as_dict(policy.get("context_strategy"))
    if goal_cs.get("mode") == "off" or goal_cs.get("enabled") is False:
        return {"mode": "off", "enabled": False}
    if goal_cs.get("mode") == "auto" or goal_cs.get("enabled") is True:
        return {**goal_cs, "mode": "auto", "enabled": True}

    if isinstance(decision, Mapping):
        dec_cs = _as_dict(decision.get("context_strategy"))
        if dec_cs.get("mode") == "auto":
            return {**dec_cs, "mode": "auto", "enabled": True}

    return {"mode": "off", "enabled": False}


def __getattr__(name: str) -> Any:
    if name not in __all__:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(import_module(".turn_hooks", __name__), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))


__all__ = [
    "CONTEXT_STRATEGY_MODES",
    "HOST_CONTEXT_STRATEGY_PROPOSAL_JSON_MAX_CHARS",
    "context_strategy_settlement_registration",
    "context_strategy_turn_registration",
    "prepare_planned_iteration_context_for_strategy",
    "read_context_strategy_state",
    "record_candidate_session_binding_for_epoch_reset",
    "resolve_context_strategy_config",
    "restore_session_binding_on_unsettled_epoch_reset",
    "verify_staged_handoff_provenance",
]
