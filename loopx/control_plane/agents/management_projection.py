"""Python facade for TypeScript-owned agent management projection policy."""

from __future__ import annotations

from collections.abc import Mapping

from ...thread_agent_binding import collect_accepted_bindings
from ..effect_runtime import EffectRuntimeRejected, effect_runtime_result
from ..runtime.time import now_utc, now_utc_iso, parse_timestamp as parse_timestamp
from ..todos.contract import normalize_required_capabilities

Payload = dict[str, object]
PayloadView = Mapping[str, object]

AGENT_MANAGEMENT_PROJECTION_SCHEMA_VERSION = "agent_management_projection_v0"
TODO_ROW_SCHEMA_VERSION = "todo_row_v0"
AGENT_MANAGEMENT_MODE = "read_only"
MAX_AGENT_ROWS = 24
MAX_AGENT_TODOS = 8
MAX_REFS = 1
MAX_SESSION_BINDING_CANDIDATES = 3
MAX_WORKSPACE_SCOPES = 4
STALE_CLAIM_THRESHOLD_HOURS = 36
MATERIAL_LIFECYCLE_CAPABILITY = "material_lifecycle"
LEASE_STATUS_UNAVAILABLE = "unavailable"

WORKER_LIFECYCLE_STATE_REGISTERED = "registered"
WORKER_LIFECYCLE_STATE_ADDRESSABLE = "addressable"
WORKER_LIFECYCLE_STATE_BOUND = "bound"
WORKER_LIFECYCLE_STATE_LAUNCHABLE = "launchable"
WORKER_LIFECYCLE_STATE_EXECUTING = "executing"
WORKER_LIFECYCLE_STATE_BLOCKED = "blocked"
WORKER_LIFECYCLE_STATE_UNKNOWN = "unknown"

EXECUTION_LANE_LIVE = "live"
EXECUTION_LANE_UNKNOWN_STATES = frozenset({"foreign_host", "unreadable"})


def _as_dict(value: object) -> Payload:
    return {str(k): v for k, v in value.items()} if isinstance(value, Mapping) else {}


def _status_projection_input(
    status_payload: PayloadView,
    *,
    include_todos: bool = True,
    include_material_frontiers: bool = False,
) -> Payload:
    run_history = _as_dict(status_payload.get("run_history"))
    raw_goals = run_history.get("goals")
    goals = [
        {
            "id": goal.get("id"),
            "coordination": {
                "registered_agents": _as_dict(goal.get("coordination")).get("registered_agents"),
            },
        }
        for goal in (raw_goals if isinstance(raw_goals, list) else [])
        if isinstance(goal, Mapping)
    ]
    sliced: Payload = {"run_history": {"goals": goals}}
    if "goal_filter" in status_payload:
        sliced["goal_filter"] = status_payload.get("goal_filter")
    if include_todos:
        queue = _as_dict(status_payload.get("attention_queue"))
        if "items" in queue:
            sliced["attention_queue"] = {"items": queue.get("items")}
        todo_index = _as_dict(status_payload.get("todo_index"))
        if todo_index:
            sliced["todo_index"] = {
                key: todo_index[key]
                for key in ("unavailable_goal_ids", "items")
                if key in todo_index
            }
    if include_material_frontiers and "agent_material_frontiers" in status_payload:
        sliced["agent_material_frontiers"] = status_payload.get("agent_material_frontiers")
    return sliced


def projected_agent_goals(
    status_payload: PayloadView,
) -> dict[str, dict[str, dict[str, list[str]]]]:
    """Return ``goal_id -> agent_id -> {spellings, open_todo_ids}`` for this view's agents."""

    result = effect_runtime_result(
        "agent.management_projection.goals",
        {"status_payload": _status_projection_input(status_payload)},
    )
    if not isinstance(result, Mapping) or not isinstance(result.get("goals"), Mapping):
        raise RuntimeError("TypeScript agent.management_projection.goals returned invalid payload")
    return {
        str(goal_id): {
            str(agent_id): {
                "spellings": [str(item) for item in work.get("spellings", []) if isinstance(item, str)],
                "open_todo_ids": [str(item) for item in work.get("open_todo_ids", []) if isinstance(item, str)],
            }
            for agent_id, work in agents.items()
            if isinstance(work, Mapping)
        }
        for goal_id, agents in result["goals"].items()
        if isinstance(agents, Mapping)
    }


def registered_agent_ids(status_payload: PayloadView) -> set[str]:
    """Return the registered Agent ids, ignoring the display cap."""

    result = effect_runtime_result(
        "agent.management_projection.registered_ids",
        {"status_payload": _status_projection_input(status_payload, include_todos=False)},
    )
    if not isinstance(result, Mapping) or not isinstance(result.get("agent_ids"), list):
        raise RuntimeError("TypeScript agent.management_projection.registered_ids returned invalid payload")
    return {item for item in result["agent_ids"] if isinstance(item, str)}


def build_agent_management_projection(
    status_payload: PayloadView,
    *,
    available_capabilities: object = None,
    execution_facts: object = None,
    after_agent_id: str | None = None,
) -> Payload:
    """Build a read-only agent management view from a status payload."""

    material_projection_enabled = MATERIAL_LIFECYCLE_CAPABILITY in set(
        normalize_required_capabilities(available_capabilities)
    )
    run_history = _as_dict(status_payload.get("run_history"))
    raw_goals = run_history.get("goals")
    accepted_bindings = collect_accepted_bindings(raw_goals if isinstance(raw_goals, list) else [])
    facts_by_agent = _as_dict(execution_facts)
    try:
        result = effect_runtime_result(
            "agent.management_projection.build",
            {
                "status_payload": _status_projection_input(
                    status_payload,
                    include_material_frontiers=material_projection_enabled,
                ),
                "material_projection_enabled": material_projection_enabled,
                "accepted_bindings": accepted_bindings,
                "execution_facts": facts_by_agent,
                "execution_facts_collected": isinstance(execution_facts, dict),
                "after_agent_id": after_agent_id,
                "generated_at": now_utc_iso(),
                "now_utc_iso": now_utc().isoformat().replace("+00:00", "Z"),
            },
        )
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from None
    if not isinstance(result, Mapping):
        raise RuntimeError("TypeScript agent.management_projection.build returned invalid payload")
    return {str(k): v for k, v in result.items()}
