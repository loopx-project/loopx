"""Opt-in OpenViking memory plugin for LoopX managed turns (Vika ownership model)."""
from __future__ import annotations

from .config import (
    OPENVIKING_MANAGED_TURN_NAMESPACE,
    OPENVIKING_MANAGED_TURN_SCHEMA,
    default_openviking_managed_turn_configuration,
    load_effective_openviking_managed_turn_setting,
    load_openviking_managed_turn_credentials,
    normalize_openviking_managed_turn_configuration,
    openviking_managed_turn_machine_configuration_namespace,
)
from .runtime import (
    OV_MANAGED_TURN_MEMORY_TYPES,
    clear_managed_turn_memory_cache,
    recall_managed_turn_memory,
    scrub_openviking_environment,
    sync_managed_turn_memory,
)
from .turn_hooks import (
    openviking_settlement_registration,
    openviking_turn_context_registration,
)

__all__ = [
    "OPENVIKING_MANAGED_TURN_NAMESPACE",
    "OPENVIKING_MANAGED_TURN_SCHEMA",
    "OV_MANAGED_TURN_MEMORY_TYPES",
    "clear_managed_turn_memory_cache",
    "default_openviking_managed_turn_configuration",
    "load_effective_openviking_managed_turn_setting",
    "load_openviking_managed_turn_credentials",
    "normalize_openviking_managed_turn_configuration",
    "openviking_managed_turn_machine_configuration_namespace",
    "openviking_settlement_registration",
    "openviking_turn_context_registration",
    "recall_managed_turn_memory",
    "scrub_openviking_environment",
    "sync_managed_turn_memory",
]
