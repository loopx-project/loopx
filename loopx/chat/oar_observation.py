"""Read a live OAR status through the adapter bound to one Chat session."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ..capabilities.native_chat.codex_adapter import CodexAppServerAdapter
from ..hosts.oar_client import OarSessionClient, default_oar_client
from .acp import ACPStdioAdapter
from .dsh import DshChatAdapter
from .oar_chat_adapter import OarChatAdapter
from .providers import ClaudeCodeAdapter

if TYPE_CHECKING:
    from ..chat_runtime import ChatRuntimeController


def _bound_session(adapter: object) -> tuple[OarSessionClient, str] | None:
    if isinstance(adapter, CodexAppServerAdapter):
        client, key = adapter.session._oar_client, adapter.session._oar_session_key
    elif isinstance(adapter, ACPStdioAdapter):
        client, key = adapter._oar_client, adapter._oar_session_key
    elif isinstance(adapter, (OarChatAdapter, DshChatAdapter, ClaudeCodeAdapter)):
        client, key = adapter.oar_client, adapter._oar_session_key
    else:
        return None
    return (client or default_oar_client(), key) if key else None


def conversation_oar_status(controller: ChatRuntimeController, session_id: str) -> dict[str, Any] | None:
    with controller.lock:
        adapter = controller.adapters.get(session_id)
        binding = _bound_session(adapter)
    if binding is None:
        return None
    client, key = binding
    telemetry = client.session_telemetry(key)
    with controller.lock:
        if controller.adapters.get(session_id) is not adapter or _bound_session(adapter) != binding:
            return None
    status = telemetry.get("status")
    if (telemetry.get("session_key") != key or not isinstance(status, dict)
            or status.get("kind") not in ("idle", "running")):
        raise ValueError("OAR session status unavailable")
    # Native status can include tool arguments, identifiers and failure text.
    # Publish only typed display values from the current session's projection.
    result: dict[str, Any] = {"kind": status["kind"]}
    phase = status.get("phase")
    if status["kind"] == "running":
        if phase in ("waiting_model", "thinking", "responding", "compacting"):
            result["phase"] = phase
        elif isinstance(phase, dict) and isinstance(phase.get("tool"), str):
            result["phase"] = "tool"
    outcome = status.get("lastTurnOutcome")
    if status["kind"] == "idle" and isinstance(outcome, dict) and outcome.get("kind") in ("completed", "aborted", "failed"):
        result["last_outcome"] = outcome["kind"]
    context = telemetry.get("context_usage")
    percent = context.get("percent") if isinstance(context, dict) else None
    if isinstance(percent, (int, float)) and not isinstance(percent, bool) and 0 <= percent <= 100:
        result["context_percent"] = percent
    persistence = telemetry.get("persistence")
    if isinstance(persistence, dict) and persistence.get("degraded") is True:
        result["persistence_degraded"] = True
        failed_count = persistence.get("failed_record_count")
        if isinstance(failed_count, int) and not isinstance(failed_count, bool) and failed_count > 0:
            result["failed_record_count"] = failed_count
    return result
