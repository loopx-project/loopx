"""Dispatch a scoped observation through LoopX's installed extension boundary."""
from __future__ import annotations

from collections.abc import Mapping
from hashlib import sha256
import json
import os
from typing import Any

from ..turn_memory.contract import (
    TURN_MEMORY_CAPABILITY_ID,
    TURN_MEMORY_PROVIDER_PROTOCOL,
    Binding,
)

RECALL_TIMEOUT_SECONDS = 5
CAPTURE_TIMEOUT_SECONDS = 5


def _digest(*parts: object) -> str:
    return sha256(json.dumps(parts, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _query(decision: Mapping[str, Any], binding: Binding, turn: str) -> str:
    from ...control_plane.quota.turn_envelope import selected_turn_todo
    from .core import build_agent_turn_query, build_agent_turn_situation

    # The orchestrated primary can differ from the provisional selection.
    selected = selected_turn_todo({
        "action": decision, "task_orchestration_contract": decision.get("task_orchestration_contract"),
    })
    situation = build_agent_turn_situation(
        {**decision, "selected_todo": selected},
        goal_id=binding.goal_id, agent_id=binding.agent_id, turn_instance_id=turn,
        workspace_ref="", project_ref="",
    )
    return build_agent_turn_query(situation)["query"]


def dispatch(
    binding: Binding, *, turn_id: str, session_id: str, content: Mapping[str, Any],
) -> dict[str, Any]:
    """A stable event identifies the write. The request digest also binds its exact bytes."""
    from ...control_plane.effect_runtime import effect_runtime_result
    from ...extensions.runtime import execute_extension_runtime_binding
    from ...extensions.runtime_bindings import resolve_optional_capability_binding
    from ...extensions.runtime_state import default_extension_state_file

    source = binding.source
    recall = source == "recall"
    operation = "recall" if recall else "capture"
    resolution = resolve_optional_capability_binding(
        extension_id=binding.extension_id, state_file=default_extension_state_file(binding.root),
        capability_id=TURN_MEMORY_CAPABILITY_ID, protocol=TURN_MEMORY_PROVIDER_PROTOCOL,
        permission=f"turn_memory.{operation}",
    )
    if resolution.binding is None:
        denied: dict[str, Any] = {
            "status": "provider_unavailable", "fail_open": True, "reason_code": resolution.status,
        }
        if not recall:
            denied["external_writes_performed"] = False
        return denied
    runtime = dict(resolution.binding)
    timeout = runtime["timeout_seconds"]
    if not isinstance(timeout, (float, int)):
        raise ValueError("extension timeout missing")
    runtime["timeout_seconds"] = min(
        timeout, RECALL_TIMEOUT_SECONDS if recall else CAPTURE_TIMEOUT_SECONDS
    )
    scope = {"goal_id": binding.goal_id, "agent_id": binding.agent_id, "goal_instance_id": binding.goal_instance_id}
    request = {
        "schema_version": TURN_MEMORY_PROVIDER_PROTOCOL,
        "operation": operation,
        "scope": scope,
        "session_key": _digest(scope, source, session_id),
        "event_id": _digest(scope, source, turn_id),
        "content": {"query": _query(content, binding, turn_id)} if recall else dict(content),
    }
    request["request_id"] = _digest(request)
    # No inherited model credentials, unrelated provider settings or credentials in JSON.
    environment = {key: os.environ[key] for key in ("PATH", "SYSTEMROOT", "LANG") if key in os.environ}
    environment["LOOPX_EXTENSION_DATA"] = str(binding.root.resolve() / "extensions" / "data" / binding.extension_id)
    # Registration, history reads and earlier items in a batch can outlive consent.
    # Recheck the original scope for every invocation, never reroute a pending request.
    if not binding.is_current():
        return {"status": "skipped"} if recall else {"status": "skipped", "external_writes_performed": False}
    response = execute_extension_runtime_binding(runtime, request=request, environment=environment)
    projected = effect_runtime_result("turn.memory", {
        "action": "project", "request_id": request["request_id"],
        "operation": operation, "response": response,
    })
    if not isinstance(projected, dict):
        raise ValueError("turn memory projection missing")
    return projected
