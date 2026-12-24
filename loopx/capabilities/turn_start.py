"""Composition of registered built-in observations at executing entrypoints.

This adapter invokes capability-owned registrations. Selection, permissions,
fact validation and cadence stay with their existing TypeScript owners.
"""
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..control_plane.capability_hooks import (
    capability_hook_request_scope,
    dispatch_turn_start_hooks,
    merge_turn_start_dispatch,
)
from ..control_plane.todos.contract import normalize_required_capabilities


def extend_turn_start_dispatch(dispatch: dict[str, Any], *, registry_path: Path,
                               runtime_root: Path, goal_id: str, agent_id: str | None,
                               available: Any, provider_options: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    if not agent_id:
        return dispatch
    from .issue_fix.pr_wait_hook import turn_start_hook as dependencies
    from ..control_plane.agents.capability_memory import turn_start_hook as capability_memory

    factories = [("issue-fix", dependencies)]
    if normalize_required_capabilities(available):
        factories.append(("agent-capability-memory", capability_memory))
    with capability_hook_request_scope():
        registrations = [hook for capability, factory in factories if (hook := factory(
            registry_path=registry_path, runtime_root=runtime_root, goal_id=goal_id,
            agent_id=agent_id, available=available,
            **(provider_options or {}).get(capability, {}),
        )) is not None]
        if not registrations:
            return dispatch
        extra = dispatch_turn_start_hooks(registrations)
    return merge_turn_start_dispatch(
        dispatch,
        extra,
        include_contexts=True,
        only_nonempty_extra=True,
        include_uncertain=True,
    )


def observe_agent_turn_context(dispatch: dict[str, Any], *, registry_path: Path,
                               runtime_root: Path, goal_id: str, agent_id: str | None,
                               read_inbox: bool, model_read: bool = True,
                               native_location: tuple[str, str] | None = None,
                               turn_instance_id: str | None = None) -> dict[str, Any]:
    """Project local context for the original Goal/Agent before work selection."""
    from .decision_context.turn_start_hook import extend_turn_start_dispatch as decision_context
    from .machine_configuration.verify_tree_config import extend_turn_start_dispatch as verify_tree
    from .semantic_preference.agent_preferences import extend_turn_start_dispatch as preferences

    if agent_id and read_inbox:
        from ..control_plane.collaboration.inbox_turn_start import turn_start_hook

        inbox = dispatch_turn_start_hooks((turn_start_hook(
            runtime_root, registry_path, goal_id, agent_id,
            model_read=model_read, native_location=native_location, turn_instance_id=turn_instance_id,
        ),))
        dispatch = merge_turn_start_dispatch(dispatch, inbox, include_uncertain=True)
    for observe in (preferences, decision_context, verify_tree):
        dispatch = observe(dispatch, registry_path=registry_path, runtime_root=runtime_root,
                           goal_id=goal_id, agent_id=agent_id)
    return dispatch


def attach_turn_start_effects(payload: dict[str, Any], dispatch: dict[str, Any]) -> None:
    """Preserve known and uncertain local effects from every registered hook."""
    if dispatch.get("registered_count") or dispatch.get("failures"):
        payload["turn_start_capability_hook_dispatch"] = dispatch
    values = [row.get("local_private_state_mutated") for row in dispatch.get("results", [])]
    if dispatch.get("uncertain_local_effects"):
        values.append(None)
    if not any(value is True or value is None for value in values):
        return
    written = True if any(value is True for value in values) else None
    effects = payload.setdefault("effects", {})
    if written is True or effects.get("state_written") is not True:
        effects["state_written"] = written
    if isinstance(payload.get("boundary"), dict):
        payload["boundary"]["read_only"] = False


def has_proven_turn_start_hook_state_write(payload: Mapping[str, Any]) -> bool:
    """True iff ``payload`` proves ``state_written=True`` originated from deterministic turn-start hooks."""
    dispatch = payload.get("turn_start_capability_hook_dispatch")
    if not isinstance(dispatch, Mapping):
        return False
    if dispatch.get("schema_version") != "loopx_turn_start_capability_hook_dispatch_v1":
        return False
    if dispatch.get("phase") != "turn_start":
        return False
    uncertain = dispatch.get("uncertain_local_effects")
    if uncertain is not None and uncertain is not False:
        return False
    results = dispatch.get("results")
    if not isinstance(results, list) or not results:
        return False
    saw_mutated = False
    for row in results:
        if not isinstance(row, Mapping):
            return False
        mutated = row.get("local_private_state_mutated")
        if not isinstance(mutated, bool):
            return False
        if mutated is True:
            saw_mutated = True
    return saw_mutated
