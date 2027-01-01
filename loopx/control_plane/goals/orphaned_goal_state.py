"""Guard goal start when Goal state or its shared route outlives its registry entry.

Filesystem route probing (`orphaned_goal_state_routes`,
`_global_registration_projection`) and host-safe `shell_arg` quoting stay owned
here; gate construction, command-pack fencing, guided-transaction fencing, and
Markdown rendering are delegated to the single TypeScript owner
(`goals/orphaned_goal_state_policy.ts`) under `goal.orphaned_state.evaluate`.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import Enum
from pathlib import Path
from typing import Any, cast

from ...global_registry import same_source_registry
from ...project_prompt import shell_arg
from ...registry import registry_goals
from ..effect_runtime import effect_runtime_projection_result
from ..projects.registry_codec import load_registry

ACTIVE_GOAL_STATE_FILENAME = "ACTIVE_GOAL_STATE.md"

ORPHANED_GOAL_STATE_CONNECTION = "orphaned_goal_state"

ORPHANED_GOAL_STATE_GATE_SCHEMA_VERSION = "loopx_orphaned_goal_state_gate_v0"

ORPHANED_GOAL_STATE_METHOD = "goal.orphaned_state.evaluate"
ORPHANED_GOAL_STATE_REQUEST_SCHEMA = "orphaned_goal_state_policy_request_v0"
ORPHANED_GOAL_STATE_RESULT_SCHEMA = "orphaned_goal_state_policy_result_v0"

# Project-local goal state has been written under each of these roots, so a goal
# absent from the registry can still own durable state in any of them. Ordered
# current route first; every match is reported, never merged or copied.
GOAL_STATE_ROOTS: tuple[tuple[str, ...], ...] = (
    (".loopx", "goals"),
    (".codex", "goals"),
    (".claude", "goals"),
    (".local", "goals"),
)

ORPHANED_GOAL_STATE_REASON = (
    "the project registry has no entry for this goal id, but goal state written for "
    "it still exists; connecting again would create a second authority over that state"
)

FORBIDDEN_UNTIL_RESOLVED = (
    "bootstrap",
    "agent_registration",
    "todo_write",
    "quota_spend",
    "host_loop_activation",
)

FENCED_COMMAND_KEYS = ("status",)

FENCED_SUBTREES = (
    "available_slash_commands",
    "host_loop_activation",
    "onboarding_hint",
)

FENCED_CONTRACT_KEYS = ("activation", "domain_route_hints", "execution_invariants")


def _wire_value(value: Any) -> Any:
    if isinstance(value, Enum):
        return _wire_value(value.value)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Mapping):
        return {str(key): _wire_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_wire_value(item) for item in value]
    return value


def _call_policy(operation: str, payload: dict[str, Any]) -> Any:
    response = effect_runtime_projection_result(
        ORPHANED_GOAL_STATE_METHOD,
        {
            "schema_version": ORPHANED_GOAL_STATE_REQUEST_SCHEMA,
            "operation": operation,
            **payload,
        },
    )
    if (
        not isinstance(response, Mapping)
        or response.get("schema_version") != ORPHANED_GOAL_STATE_RESULT_SCHEMA
    ):
        raise RuntimeError(
            "TypeScript goal.orphaned_state.evaluate returned an invalid response"
        )
    return response.get("result")


def orphaned_goal_state_routes(project: Path, goal_id: str) -> list[str]:
    """List existing state files for ``goal_id`` as project-relative routes.

    Routes stay relative because this projection reaches host-facing packets; an
    absolute path would carry the operator's filesystem into those artifacts.
    """

    return [
        path.relative_to(project).as_posix()
        for path in (
            project.joinpath(*root).joinpath(goal_id, ACTIVE_GOAL_STATE_FILENAME)
            for root in GOAL_STATE_ROOTS
        )
        if path.is_file()
    ]


def orphaned_goal_state_projection(project: Path, goal_id: str) -> dict[str, Any] | None:
    """Return the orphaned-state fact for ``goal_id``, or ``None`` when nothing is orphaned."""

    routes = orphaned_goal_state_routes(project, goal_id)
    if not routes:
        return None
    result = _call_policy("build_projection", {"goal_id": goal_id, "routes": routes})
    return cast(dict[str, Any], result) if isinstance(result, dict) else None


def _global_registration_projection(
    shared_registry: Path, source_registry: str, goal_id: str,
) -> dict[str, Any] | None:
    """Project a matching route when the shared registry is readable."""
    try:
        global_payload = load_registry(shared_registry)
    except (OSError, ValueError):
        return None
    source = {"source_registry": source_registry}
    if not any(
        item.get("id") == goal_id and same_source_registry(item, source)
        for item in registry_goals(global_payload)
    ):
        return None
    result = _call_policy("build_global_projection", {"goal_id": goal_id})
    return cast(dict[str, Any], result) if isinstance(result, dict) else None


def absent_goal_connection(
    *,
    base_connection: dict[str, Any],
    shared_registry: Path,
    goal_id: str,
    state_file: Path,
    registry_exists: bool,
    absence_connection: str,
    absence_reason: str,
    known_goal_ids: list[str] | None = None,
) -> dict[str, Any]:
    """Project a missing registration, fenced if its state or shared route survives."""

    project = str(base_connection.get("project") or "")
    projection = orphaned_goal_state_projection(Path(project), goal_id) if project else None
    if projection is None:
        projection = _global_registration_projection(
            shared_registry, str(base_connection["registry"]), goal_id
        )
    return cast(
        dict[str, Any],
        _call_policy(
            "absent_goal_connection",
            {
                "base_connection": _wire_value(base_connection),
                "goal_id": goal_id,
                "state_file": str(state_file),
                "state_file_exists": state_file.exists(),
                "registry_exists": registry_exists,
                "absence_connection": absence_connection,
                "absence_reason": absence_reason,
                "known_goal_ids": list(known_goal_ids) if known_goal_ids is not None else None,
                "projection": projection,
            },
        ),
    )


def orphaned_goal_state_gate(
    projection: dict[str, Any],
    *,
    project: str,
    command_prefix: str,
    status_command: str,
) -> dict[str, Any]:
    """Project the next steps orphaned state allows: inspect, then back up."""

    return cast(
        dict[str, Any],
        _call_policy(
            "orphaned_goal_state_gate",
            {
                "projection": _wire_value(projection),
                "quoted_project": shell_arg(project),
                "command_prefix": command_prefix,
                "status_command": status_command,
            },
        ),
    )


def fence_command_pack(command_pack: dict[str, Any], *, command_prefix: str) -> None:
    """Leave a command pack over orphaned state with no mutation continuation."""

    projection = command_pack["project_connection"].get("orphaned_goal_state")
    if projection is None:
        return
    commands = command_pack["commands"]
    patch = _call_policy(
        "fence_command_pack",
        {
            "projection": _wire_value(projection),
            "command_keys": list(commands),
            "status_command": str(commands["status"]),
            "quoted_project": shell_arg(str(command_pack.get("project") or "")),
            "command_prefix": command_prefix,
        },
    )
    if not isinstance(patch, dict):
        return
    for key in patch.get("cleared_command_keys", ()):
        commands[key] = None
    for key in patch.get("cleared_subtrees", ()):
        command_pack[key] = None
    contract = command_pack.get("goal_start_contract")
    if isinstance(contract, dict):
        for key in patch.get("cleared_contract_keys", ()):
            contract.pop(key, None)
    safety = command_pack["safety_contract"]
    safety.update(patch["safety_updates"])
    command_pack["orphaned_goal_state"] = patch["orphaned_goal_state"]
    command_pack["recommended_next_step"] = patch["recommended_next_step"]


def guided_fence(gate: dict[str, Any]) -> dict[str, Any]:
    """The guided-transaction fields that replace every continuation step."""

    return cast(dict[str, Any], _call_policy("guided_fence", {"gate": _wire_value(gate)}))


def fenced_standalone_message(command_pack: dict[str, Any]) -> str:
    """Render the standalone command pack for an orphaned Goal."""

    return cast(
        str,
        _call_policy(
            "fenced_standalone_message",
            {
                "command_pack": _wire_value(
                    {
                        "project": command_pack.get("project"),
                        "goal_id": command_pack.get("goal_id"),
                        "orphaned_goal_state": command_pack.get("orphaned_goal_state"),
                    }
                )
            },
        ),
    )


def render_guided_lines(transaction: dict[str, Any]) -> str:
    """Render the orphan gate section of the guided Markdown, or nothing."""

    gate = transaction.get("orphaned_goal_state_gate")
    if not isinstance(gate, dict):
        return ""
    return cast(
        str,
        _call_policy(
            "render_guided_lines",
            {"transaction": _wire_value({"orphaned_goal_state_gate": gate})},
        ),
    )
