"""OpenViking provider adapter for the provider-neutral `turn-memory` Domain Capability."""
from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ...capabilities.turn_memory.contract import (
    TurnMemoryInteraction,
    TurnMemoryScope,
)
from . import runtime as _ov_runtime
from .config import load_effective_openviking_managed_turn_setting
from .transport import OpenVikingManagedTurnClient


class OpenVikingTurnMemoryProvider:
    """Built-in OpenViking implementation of LoopX's `TurnMemoryProvider` protocol."""

    provider_id: str = "openviking"
    readback_slot: str = "openviking_memory"
    settlement_hook_id: str = "openviking-managed-turn.settlement"

    def __init__(self, *, client: OpenVikingManagedTurnClient | None = None) -> None:
        self._client = client

    def is_recall_enabled(self, runtime_root: Path) -> bool:
        if not (runtime_root / "machine" / "configuration.json").is_file():
            return False
        setting = load_effective_openviking_managed_turn_setting(runtime_root)
        return setting.get("enabled") is True and setting.get("auto_recall") is True

    def is_capture_enabled(self, runtime_root: Path) -> bool:
        if not (runtime_root / "machine" / "configuration.json").is_file():
            return False
        setting = load_effective_openviking_managed_turn_setting(runtime_root)
        return setting.get("enabled") is True and setting.get("auto_sync") is True

    def recall(
        self,
        scope: TurnMemoryScope,
        *,
        epoch: str,
        query: str,
    ) -> Mapping[str, Any] | None:
        return _ov_runtime.recall_managed_turn_memory(
            runtime_root=scope.runtime_root,
            goal_id=scope.goal_id,
            agent_id=scope.agent_id,
            epoch=epoch,
            query=query,
            include_goal_shared=scope.goal_shared,
            client=self._client,
        )

    def capture(
        self,
        scope: TurnMemoryScope,
        interaction: TurnMemoryInteraction,
    ) -> Mapping[str, Any]:
        return _ov_runtime.sync_managed_turn_memory(
            runtime_root=scope.runtime_root,
            goal_id=scope.goal_id,
            agent_id=scope.agent_id,
            epoch=interaction.epoch,
            turn_key=interaction.turn_key,
            inbound_summary=interaction.inbound_text,
            outbound_summary=interaction.outbound_text,
            compacted=interaction.compacted,
            commit_immediately=interaction.commit_immediately,
            share_to_goal_scope=bool(scope.goal_shared and interaction.share_to_goal_scope),
            client=self._client,
        )
