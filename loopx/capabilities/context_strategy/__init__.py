"""Agent-proposed context working-set strategy capability over HostCapabilities and Core gates."""

from .turn_hooks import (
    CONTEXT_STRATEGY_MODES,
    HOST_CONTEXT_STRATEGY_PROPOSAL_JSON_MAX_CHARS,
    context_strategy_settlement_registration,
    context_strategy_turn_registration,
    prepare_planned_iteration_context_for_strategy,
    read_context_strategy_state,
    resolve_context_strategy_config,
    restore_session_binding_on_unsettled_epoch_reset,
)

__all__ = [
    "CONTEXT_STRATEGY_MODES",
    "HOST_CONTEXT_STRATEGY_PROPOSAL_JSON_MAX_CHARS",
    "context_strategy_settlement_registration",
    "context_strategy_turn_registration",
    "prepare_planned_iteration_context_for_strategy",
    "read_context_strategy_state",
    "resolve_context_strategy_config",
    "restore_session_binding_on_unsettled_epoch_reset",
]
