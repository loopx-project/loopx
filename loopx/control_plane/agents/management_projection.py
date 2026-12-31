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


def _goal_row(row: object) -> object:
    """Agent discovery needs identity and state, never the full display record."""
    if not isinstance(row, Mapping):
        return row
    fields = ("goal_id", "todo_id", "role", "source", "claimed_by", "agent_id", "status", "done")
    # Legacy rows can be distinguished only by index and literal text. Leave
    # nonstandard ids to the TS owner, including its whitespace rules.
    todo_id = row.get("todo_id")
    if not isinstance(todo_id, str) or not todo_id.isascii() or not todo_id.strip():
        fields += ("index", "text", "title")
    return {key: row[key] for key in fields if key in row}


def _management_todos(status: PayloadView, *, discovery: bool) -> Payload:
    """Ship list carriers, leaving lane choice, filtering and precedence to collectStatusTodos."""
    def rows(value: object) -> object:
        return [_goal_row(row) for row in value] if discovery and isinstance(value, list) else value

    def carrier(owner: PayloadView) -> Payload:
        result: Payload = {}
        if "agent_lane_next_action" in owner:
            hint = owner["agent_lane_next_action"]
            result["agent_lane_next_action"] = _goal_row(hint) if discovery else hint
        group = owner.get("agent_todos")
        if isinstance(group, Mapping):
            result["agent_todos"] = {key: rows(value) for key, value in group.items()
                                     if isinstance(value, list) and value}
        return result

    def item(row: object) -> object:
        if not isinstance(row, Mapping):
            return row
        result = {key: row[key] for key in ("goal_id", "todo_source") if key in row}
        result.update(carrier(row))
        asset = row.get("project_asset")
        if isinstance(asset, Mapping):
            result["project_asset"] = carrier(asset)
        return result

    wire: Payload = {}
    queue = _as_dict(status.get("attention_queue"))
    if "items" in queue:
        items = queue["items"]
        wire["attention_queue"] = {"items": [item(row) for row in items] if isinstance(items, list) else items}
    index = _as_dict(status.get("todo_index"))
    if index:
        wire["todo_index"] = {key: rows(index[key]) if key == "items" else index[key]
                              for key in ("unavailable_goal_ids", "items") if key in index}
    return wire


def _status_projection_input(
    status_payload: PayloadView,
    *,
    include_todos: bool = True,
    discovery: bool = False,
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
        sliced.update(_management_todos(status_payload, discovery=discovery))
    if include_material_frontiers and "agent_material_frontiers" in status_payload:
        sliced["agent_material_frontiers"] = status_payload.get("agent_material_frontiers")
    return sliced


def projected_agent_goals(
    status_payload: PayloadView,
) -> dict[str, dict[str, dict[str, list[str]]]]:
    """Return ``goal_id -> agent_id -> {spellings, open_todo_ids}`` for this view's agents."""

    result = effect_runtime_result(
        "agent.management_projection.goals",
        {"status_payload": _status_projection_input(status_payload, discovery=True)},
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
