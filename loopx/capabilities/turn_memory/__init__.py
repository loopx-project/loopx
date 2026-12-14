"""Provider-neutral Domain Capability for automatic Turn memory across quota and managed turns."""
from __future__ import annotations

from .contract import (
    TURN_MEMORY_CAPABILITY_ID,
    TURN_MEMORY_CONTEXT_MAX_BYTES,
    TURN_MEMORY_PROVIDER_PROTOCOL,
    TURN_MEMORY_RECALL_SCHEMA,
    TURN_MEMORY_SYNC_SCHEMA,
    TurnMemoryInteraction,
    TurnMemoryProvider,
    TurnMemoryScope,
    list_turn_memory_providers,
    register_turn_memory_provider,
    resolve_turn_memory_provider,
    unregister_turn_memory_provider,
)
from .hooks import (
    capture_channel_turn_memory,
    capture_explicit_preference_memory,
    capture_quota_refresh_memory,
    capture_quota_spend_memory,
    turn_memory_context_registration,
    turn_memory_settlement_registration,
)
from .policy import (
    INTERACTIVE_IMMEDIATE_COMMIT_SURFACES,
    build_turn_memory_interaction,
    detect_preference_or_feedback_signal,
)

__all__ = [
    "INTERACTIVE_IMMEDIATE_COMMIT_SURFACES",
    "TURN_MEMORY_CAPABILITY_ID",
    "TURN_MEMORY_CONTEXT_MAX_BYTES",
    "TURN_MEMORY_PROVIDER_PROTOCOL",
    "TURN_MEMORY_RECALL_SCHEMA",
    "TURN_MEMORY_SYNC_SCHEMA",
    "TurnMemoryInteraction",
    "TurnMemoryProvider",
    "TurnMemoryScope",
    "build_turn_memory_interaction",
    "capture_channel_turn_memory",
    "capture_explicit_preference_memory",
    "capture_quota_refresh_memory",
    "capture_quota_spend_memory",
    "detect_preference_or_feedback_signal",
    "list_turn_memory_providers",
    "register_turn_memory_provider",
    "resolve_turn_memory_provider",
    "turn_memory_context_registration",
    "turn_memory_settlement_registration",
    "unregister_turn_memory_provider",
]
