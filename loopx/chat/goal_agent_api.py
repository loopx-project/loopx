"""Loopback Chat API boundary for registered Goal members and their original conversations."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any, TypedDict

from ..cli_commands.registry_admin import register_agent_via_source_registry

if TYPE_CHECKING:
    from .server import ChatRequestHandler


class ManagedSessionDirectory(TypedDict):
    ok: bool
    schema_version: str
    goal_id: str
    managed_agent_id: str
    goal_instance_id: str | None
    sessions: list[dict[str, object]]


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


def managed_history_query(handler: ChatRequestHandler) -> dict[str, list[str]]:
    """Map the exact member's opening preference to the standard history reader."""
    limits = handler.headers.get_all("X-LoopX-Managed-History-Limit", [])
    return {"message_limit": limits, "message_order": ["tail"]} if limits else {}


def handle_list_goal_agent_sessions(handler: ChatRequestHandler, query: dict[str, list[str]]) -> None:
    # Agent registration is distinct from the executor's agent_id. Reuse Core's exact identity admission.
    from ..capabilities.native_chat.steward_managed_mode import registered_managed_session_identity
    from .oar_observation import managed_oar_permission

    if (set(query) - {"session_id"} != {"goal_id", "managed_agent_id"}
            or any(len(values) != 1 or not values[0] for values in query.values())):
        return handler._send_error("select one exact registered Goal and Agent", status=400)
    goal_id, managed_agent_id = query["goal_id"][0], query["managed_agent_id"][0]
    try:
        # Directory reads follow the registered Goal. The execution host
        # separately admits its private checkout before starting work.
        store = handler.server.chat_store
        # A bound sidebar already knows the receiver. Never enumerate siblings to refresh one row.
        selected = query.get("session_id")
        opening = getattr(handler, "headers", {}).get("X-LoopX-Managed-History") if selected else None
        binding = dict(registry_path=handler.server.registry_path, goal_id=goal_id, agent_id=managed_agent_id)
        # Exact opens admit the Session and registration together. Publication
        # still rechecks both after reading history.
        identity = None if opening is not None else registered_managed_session_identity(**binding)
        rows: list[dict[str, Any]]
        if selected:
            rows = [{"session_id": selected[0]}]
        else:
            assert identity is not None
            rows = store.list_sessions(goal_id=goal_id, channel_id=identity["channel_id"])
        sessions = []
        admitted = None
        for row in rows:
            session = store.load_session(row["session_id"])
            if not session or session.get("session_id") != row["session_id"] or session.get("managed_agent_id") != managed_agent_id:
                continue
            try:
                bound = registered_managed_session_identity(**binding, session=session)
            except (ValueError, RuntimeError):
                continue
            if selected:
                identity = bound
                admitted = session
                row = store.public_session(session)
                permission = managed_oar_permission(handler.server.runtime_controller, session)
                if permission is not None:
                    row["managed_permission"] = permission
            sessions.append(row)
        if identity is None:
            return handler._send_error("Managed conversation unavailable.", status=409)
        directory: ManagedSessionDirectory = {"ok": True, "schema_version": "loopx_chat_session_list_v1",
            "goal_id": goal_id, "managed_agent_id": managed_agent_id,
            "goal_instance_id": identity["goal_instance_id"], "sessions": sessions}
        # A normal list or revision poll never projects history. Only the exact,
        # admitted receiver can opt in, including the legacy null Goal lifetime.
        if selected and opening is not None:
            if (admitted is None or opening != json.dumps(identity["goal_instance_id"])
                    or sessions[0]["goal_instance_id"] != identity["goal_instance_id"]):
                return handler._send_error("Managed conversation unavailable.", status=409)
            return handler._session_snapshot(selected[0], managed_open=(directory, admitted))
        return handler._send_json(directory)
    except (ValueError, RuntimeError, OSError, KeyError):
        return handler._send_error("The registered Agent's original managed conversations are unavailable.", status=409)
