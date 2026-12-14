"""Read a live OAR status through the adapter bound to one Chat session."""
from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from ..capabilities.native_chat.codex_adapter import CodexAppServerAdapter
from ..hosts.oar_client import OarSessionClient, default_oar_client, read_public_oar_status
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


def managed_oar_permission(controller: ChatRuntimeController, session: dict[str, Any]) -> dict[str, Any] | None:
    """Observe the registered session without opening, resuming or probing a provider."""
    from ..capabilities.native_chat.steward_managed_mode import managed_session_host_for_session

    if not session.get("managed_agent_id") or managed_session_host_for_session(session) != "oar":
        return None
    # Managed OAR turns require this mode even when the adapter was evicted.
    # A matching binding confirms configuration, never process liveness.
    required = "unrestricted_explicit"
    confirmed = managed_oar_binding_matches(controller, session)
    return {"required_mode": required, "adapter_mode": required if confirmed else None}


def managed_oar_binding_matches(controller: ChatRuntimeController, session: dict[str, Any]) -> bool:
    """Check an existing managed OAR binding without starting a transport."""
    from ..capabilities.native_chat.managed_worktree import observed_worktree
    from .endpoint_catalog import OAR_CHAT_RUNTIME_BY_AGENT_ID

    runtime_id = OAR_CHAT_RUNTIME_BY_AGENT_ID[session["executor_endpoint_id"]]["runtime_id"]
    # The checkout can change without changing the upstream thread. Check
    # the Git registration outside the controller lock and never repair on read.
    try:
        workspace = observed_worktree(controller.store, session) or Path(session["managed_workspace_path"])
        if not workspace.is_dir() or workspace.resolve(strict=True) != workspace:
            return False
    except (KeyError, OSError, RuntimeError, TypeError, ValueError):
        return False
    with controller.lock:
        adapter = controller.adapters.get(session["session_id"])
        return (
            isinstance(adapter, OarChatAdapter)
            and adapter.runtime_id == runtime_id
            and adapter.work_dir == workspace
            and adapter.current_model_id == session.get("agent_model_id")
            and all(session.get(key) == value for key, value in adapter.model_settings.items())
            and adapter.upstream_thread_id == session.get("upstream_thread_id")
            and session.get("requested_agent_model_id") in (None, adapter.current_model_id)
            and session.get("requested_agent_reasoning_effort") in (None, adapter.resolved_reasoning_effort)
            and adapter.permission_mode == "unrestricted_explicit"
            and not adapter._unhealthy
            and bool(adapter._oar_session_key)
        )


def conversation_oar_status(controller: ChatRuntimeController, session_id: str) -> dict[str, Any] | None:
    with controller.lock:
        adapter = controller.adapters.get(session_id)
        binding = _bound_session(adapter)
    if binding is None:
        return None
    client, key = binding
    observation = read_public_oar_status(client, key, timeout=5.0)
    with controller.lock:
        if controller.adapters.get(session_id) is not adapter or _bound_session(adapter) != binding:
            return None
    return observation
