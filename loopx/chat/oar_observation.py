"""Read a live OAR status through the adapter bound to one Chat session."""
from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ..capabilities.native_chat.codex_adapter import CodexAppServerAdapter
from ..hosts.oar_client import OarSessionClient, default_oar_client, public_oar_status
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
    telemetry = client.session_telemetry(key, status_only=True)
    with controller.lock:
        if controller.adapters.get(session_id) is not adapter or _bound_session(adapter) != binding:
            return None
    return public_oar_status(telemetry, key)
