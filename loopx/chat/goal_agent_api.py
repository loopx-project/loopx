"""Loopback Chat API boundary for registering a named agent_id on an existing Goal."""

from __future__ import annotations

from typing import Any

from ..cli_commands.registry_admin import register_agent_via_source_registry

CHAT_GOAL_AGENTS_PATH = "/api/chat/goals/agents"


def _compact_text(value: Any, *, limit: int = 160) -> str:
    return " ".join(str(value or "").split())[:limit].strip()


def handle_register_goal_agent(handler: Any) -> None:
    """Register one named agent_id onto an existing Goal via the canonical registry owner."""
    try:
        body = handler._read_json()
        unknown = set(body) - {"goal_id", "agent_id", "require_new"}
        if unknown:
            raise ValueError("unknown goal agent registration field")
        goal_id = _compact_text(body.get("goal_id"), limit=160)
        if not goal_id:
            raise ValueError("goal_id is required")
        raw_agent = body.get("agent_id")
        if not isinstance(raw_agent, str) or not raw_agent.strip():
            raise ValueError("agent_id is required")
        if "," in raw_agent:
            raise ValueError("agent_id must name a single agent")
        require_new = body.get("require_new", True)
        if not isinstance(require_new, bool):
            raise ValueError("require_new must be a boolean")
        handler._registry_and_goal(goal_id)
        runtime_root_arg = (
            str(handler.server.runtime_root_override)
            if handler.server.runtime_root_override is not None
            else None
        )
        result = register_agent_via_source_registry(
            runtime_root_arg=runtime_root_arg,
            registry_path_arg=handler.server.registry_path,
            goal_id=goal_id,
            agent_ids=[raw_agent.strip()],
            execute=True,
            require_new=require_new,
            require_active=True,
        )
    except Exception as exc:  # noqa: BLE001 - return typed local validation error to UI.
        handler._send_error(str(exc), status=400)
        return

    if not result.get("ok"):
        error_kind = str(result.get("error_kind") or "")
        if not error_kind:
            sync_obj = result.get("global_sync")
            if isinstance(sync_obj, dict):
                error_kind = str(sync_obj.get("error_kind") or "")
        status_code = (
            409
            if error_kind in {"agent_identity_already_registered", "goal_stopped"}
            else 403
            if error_kind == "global_registry_write_denied"
            else 400
            if error_kind in {"agent_identity_invalid", "agent_identity_empty"}
            else 500
        )
        handler._send_json(
            {
                "ok": False,
                "schema_version": "loopx_chat_goal_agent_register_v1",
                "goal_id": goal_id,
                "error_kind": error_kind or "registration_failed",
                "error": str(result.get("error") or "could not register agent"),
                "registered_agents": list(result.get("registered_agents") or []),
            },
            status=status_code,
        )
        return

    requested = list(result.get("requested_agents") or [])
    canonical_agent = str(requested[0]) if requested else raw_agent.strip().lower()
    handler._send_json(
        {
            "ok": True,
            "schema_version": "loopx_chat_goal_agent_register_v1",
            "goal_id": goal_id,
            "agent_id": canonical_agent,
            "registered_agents": list(result.get("registered_agents") or []),
            "changed": bool(result.get("changed")),
            "written": bool(result.get("written")),
        },
        status=201 if result.get("written") else 200,
    )
