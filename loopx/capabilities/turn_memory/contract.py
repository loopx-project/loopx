"""Provider-neutral Domain Capability contract for automatic Turn memory."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
import threading
from typing import Any, Protocol, runtime_checkable

TURN_MEMORY_CAPABILITY_ID = "turn-memory"
TURN_MEMORY_PROVIDER_PROTOCOL = "turn_memory_provider_v1"
TURN_MEMORY_RECALL_SCHEMA = "turn_memory_recall_v1"
TURN_MEMORY_SYNC_SCHEMA = "turn_memory_sync_v1"
TURN_MEMORY_CONTEXT_MAX_BYTES = 24_576


@dataclass(frozen=True)
class TurnMemoryScope:
    """Authoritative identity scope for one advisory recall or post-turn capture."""

    runtime_root: Path
    goal_id: str
    agent_id: str
    goal_shared: bool = True


@dataclass(frozen=True)
class TurnMemoryInteraction:
    """Normalized public-safe interaction payload captured after a Turn."""

    turn_key: str
    epoch: str
    surface: str
    inbound_text: str
    outbound_text: str
    compacted: bool = False
    feedback_detected: bool = False
    commit_immediately: bool = False
    share_to_goal_scope: bool = False


@runtime_checkable
class TurnMemoryProvider(Protocol):
    """Pluggable provider interface for automatic pre-turn recall and post-turn capture."""

    provider_id: str
    readback_slot: str

    def is_recall_enabled(self, runtime_root: Path) -> bool:
        ...

    def is_capture_enabled(self, runtime_root: Path) -> bool:
        ...

    def recall(
        self,
        scope: TurnMemoryScope,
        *,
        epoch: str,
        query: str,
    ) -> Mapping[str, Any] | None:
        ...

    def capture(
        self,
        scope: TurnMemoryScope,
        interaction: TurnMemoryInteraction,
    ) -> Mapping[str, Any]:
        ...


_REGISTRY_LOCK = threading.Lock()
_PROVIDERS: dict[str, TurnMemoryProvider] = {}
_BUILTIN_BOOTSTRAPPED = False


def register_turn_memory_provider(provider: TurnMemoryProvider) -> None:
    """Register a pluggable TurnMemoryProvider by its stable provider_id."""
    pid = str(getattr(provider, "provider_id", "") or "").strip()
    if not pid:
        raise ValueError("TurnMemoryProvider requires a non-empty provider_id")
    with _REGISTRY_LOCK:
        _PROVIDERS[pid] = provider


def unregister_turn_memory_provider(provider_id: str) -> None:
    """Remove a registered provider (primarily for isolated tests and reloads)."""
    with _REGISTRY_LOCK:
        _PROVIDERS.pop(str(provider_id or "").strip(), None)


def _ensure_builtin_providers_loaded() -> None:
    global _BUILTIN_BOOTSTRAPPED
    with _REGISTRY_LOCK:
        if _BUILTIN_BOOTSTRAPPED:
            return
        _BUILTIN_BOOTSTRAPPED = True
    try:
        from ...extensions.openviking_managed_turn.provider_adapter import (
            OpenVikingTurnMemoryProvider,
        )
    except ImportError:
        return
    with _REGISTRY_LOCK:
        _PROVIDERS.setdefault("openviking", OpenVikingTurnMemoryProvider())


def list_turn_memory_providers() -> tuple[str, ...]:
    """Return registered TurnMemoryProvider identifiers."""
    _ensure_builtin_providers_loaded()
    with _REGISTRY_LOCK:
        return tuple(_PROVIDERS.keys())


def resolve_turn_memory_provider(
    runtime_root: Path | None,
    *,
    provider_id: str | None = None,
    for_capture: bool = False,
) -> TurnMemoryProvider | None:
    """Resolve the active TurnMemoryProvider for this runtime without hardcoding backends."""
    if runtime_root is None:
        return None
    _ensure_builtin_providers_loaded()
    with _REGISTRY_LOCK:
        if provider_id:
            candidates = [p for pid, p in _PROVIDERS.items() if pid == provider_id]
        else:
            # Prefer custom registered providers ahead of built-in defaults.
            custom = [p for pid, p in _PROVIDERS.items() if pid != "openviking"]
            builtin = [p for pid, p in _PROVIDERS.items() if pid == "openviking"]
            candidates = [*custom, *builtin]
    for provider in candidates:
        try:
            enabled = (
                provider.is_capture_enabled(runtime_root)
                if for_capture
                else provider.is_recall_enabled(runtime_root)
            )
        except Exception:  # noqa: BLE001 - provider readiness checks fail open.
            continue
        if enabled:
            return provider
    return None
