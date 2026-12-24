"""Transport for TypeScript-owned agent membership and status compaction."""
from __future__ import annotations

from typing import Any, cast

from ..effect_runtime import effect_runtime_result

AGENT_LANE_STATUS_PAYLOAD_COMPACTION_SCHEMA_VERSION = "agent_lane_status_payload_compaction_v0"
AGENT_LANE_STATUS_FRONTIER_COMPACTION_SCHEMA_VERSION = "agent_lane_goal_frontier_compaction_v0"
AGENT_LANE_STATUS_HISTORY_COMPACTION_SCHEMA_VERSION = "agent_lane_run_history_compaction_v0"
AGENT_LANE_STATUS_MANAGEMENT_COMPACTION_SCHEMA_VERSION = "agent_lane_management_compaction_v0"
AGENT_LANE_STATUS_GOAL_CHANNEL_COMPACTION_SCHEMA_VERSION = "agent_lane_goal_channel_compaction_v0"

_PROJECT_ASSET_CANONICAL_FIELDS: tuple[str, ...] = (
    "active_state_next_action",
    "agent_interaction_summary",
    "agent_lane_frontier_hint",
    "agent_lane_next_action",
    "agent_lane_recommendation",
    "agent_member",
    "agent_reward_memory",
    "autonomous_replan_ack",
    "autonomous_replan_obligation",
    "bounded_research_frontier",
    "completed_todo_archive_warning",
    "control_plane",
    "external_progress_review",
    "goal_frontier_projection",
    "latest_run_recommended_action",
    "latest_run_recommended_action_source",
    "next_action_projection_warning",
    "stale_latest_run_warning",
)
_ATTENTION_ITEM_WIRE_KEYS: frozenset[str] = frozenset(
    (*_PROJECT_ASSET_CANONICAL_FIELDS, "project_asset", "goal_channel_projection")
)
_PROJECT_ASSET_WIRE_KEYS: frozenset[str] = frozenset(
    (*_PROJECT_ASSET_CANONICAL_FIELDS, "next_action")
)
_COMPACT_RUN_KEYS: tuple[str, ...] = (
    "goal_id",
    "agent_id",
    "classification",
    "generated_at",
    "lifecycle_phase",
    "lifecycle_flags",
    "recommended_action",
)
_RUN_HISTORY_SCALAR_KEYS: tuple[str, ...] = ("available", "run_count", "goal_count")
_MANAGEMENT_TOP_KEYS: tuple[str, ...] = (
    "schema_version",
    "generated_at",
    "goal_id",
    "mode",
    "source_summary",
    "truth_contract",
)
_GOAL_CHANNEL_OMITTED_COUNT_KEYS: frozenset[str] = frozenset(
    {"agent_todos", "user_todos", "recent_events", "active_leases", "source_warnings"}
)


def _trimmed_str(value: object) -> str:
    if value is None or value is False or value == "":
        return ""
    if value is True:
        return "true"
    if isinstance(value, (int, float)) and value == 0:
        return ""
    return str(value).strip()


def _slice_run_history_for_wire(history: object, safe_agent_id: str) -> object:
    if not isinstance(history, dict):
        return history
    sliced: dict[str, Any] = {
        key: history[key] for key in _RUN_HISTORY_SCALAR_KEYS if key in history
    }
    recent_runs = history.get("recent_runs")
    if isinstance(recent_runs, list):
        matched_first = False
        sliced_runs: list[object] = []
        for run in recent_runs:
            if not isinstance(run, dict):
                sliced_runs.append(run)
                continue
            if not matched_first and _trimmed_str(run.get("agent_id")) == safe_agent_id:
                matched_first = True
                sliced_runs.append({key: run[key] for key in _COMPACT_RUN_KEYS if key in run})
            else:
                sliced_runs.append({"agent_id": run["agent_id"]} if "agent_id" in run else {})
        sliced["recent_runs"] = sliced_runs
    goals = history.get("goals")
    if isinstance(goals, list):
        sliced_goals: list[dict[str, Any]] = []
        for goal in goals:
            if not isinstance(goal, dict):
                continue
            semantic_history = goal.get("semantic_history")
            if not isinstance(semantic_history, dict):
                continue
            current_context: dict[str, Any] | None = None
            contexts = semantic_history.get("agents")
            if isinstance(contexts, list):
                for context_entry in contexts:
                    if isinstance(context_entry, dict) and _trimmed_str(context_entry.get("agent_id")) == safe_agent_id:
                        current_context = context_entry
                        break
            owner_correction = semantic_history.get("latest_owner_correction_run")
            has_owner_correction = isinstance(owner_correction, dict)
            if current_context is None and not has_owner_correction:
                continue
            compact_history: dict[str, Any] = {
                "schema_version": semantic_history.get("schema_version"),
                "agents": [current_context] if current_context is not None else [],
            }
            if has_owner_correction:
                compact_history["latest_owner_correction_run"] = owner_correction
            sliced_goals.append({"id": goal.get("id"), "semantic_history": compact_history})
        sliced["goals"] = sliced_goals
    return sliced


def _slice_agent_management_for_wire(projection: object, safe_agent_id: str) -> object:
    if not isinstance(projection, dict):
        return projection
    sliced: dict[str, Any] = {
        key: projection[key] for key in _MANAGEMENT_TOP_KEYS if key in projection
    }
    agents = projection.get("agents")
    if isinstance(agents, list):
        matched_first = False
        sliced_agents: list[object] = []
        for agent_entry in agents:
            if not isinstance(agent_entry, dict):
                sliced_agents.append(agent_entry)
                continue
            if not matched_first and _trimmed_str(agent_entry.get("agent_id")) == safe_agent_id:
                matched_first = True
                sliced_agents.append(agent_entry)
            else:
                sliced_agents.append(
                    {"agent_id": agent_entry["agent_id"]} if "agent_id" in agent_entry else {}
                )
        sliced["agents"] = sliced_agents
    return sliced


def _count_placeholder(value: object) -> object:
    if isinstance(value, list):
        return [None] * len(value)
    if isinstance(value, dict):
        return {str(index): None for index in range(len(value))}
    if isinstance(value, str):
        return "x" * len(value)
    return value


def _slice_goal_channel_for_wire(channel: object) -> object:
    if not isinstance(channel, dict):
        return channel
    return {
        key: _count_placeholder(value) if key in _GOAL_CHANNEL_OMITTED_COUNT_KEYS else value
        for key, value in channel.items()
    }


_EMPTY_PROJECT_ASSET_WIRE_PLACEHOLDER_KEY = "__loopx_nonempty_asset__"


def _slice_attention_queue_for_wire(
    queue: object,
) -> tuple[object, list[tuple[frozenset[str] | None, frozenset[str] | None, bool]] | None]:
    if not isinstance(queue, dict) or not isinstance(queue.get("items"), list):
        return queue, None
    sliced_items: list[object] = []
    sent_specs: list[tuple[frozenset[str] | None, frozenset[str] | None, bool]] = []
    for entry in queue["items"]:
        if not isinstance(entry, dict):
            sliced_items.append(entry)
            sent_specs.append((None, None, False))
            continue
        sliced_entry: dict[str, Any] = {}
        sent_asset_keys: frozenset[str] | None = None
        used_asset_placeholder = False
        for key in _ATTENTION_ITEM_WIRE_KEYS:
            if key not in entry:
                continue
            value = entry[key]
            if key == "goal_channel_projection":
                sliced_entry[key] = _slice_goal_channel_for_wire(value)
            elif key == "project_asset" and isinstance(value, dict) and value:
                asset_slice = {
                    asset_key: value[asset_key]
                    for asset_key in _PROJECT_ASSET_WIRE_KEYS
                    if asset_key in value
                }
                if asset_slice:
                    sliced_entry[key] = asset_slice
                    sent_asset_keys = frozenset(asset_slice)
                else:
                    sliced_entry[key] = {_EMPTY_PROJECT_ASSET_WIRE_PLACEHOLDER_KEY: True}
                    sent_asset_keys = frozenset()
                    used_asset_placeholder = True
            else:
                sliced_entry[key] = value
        sliced_items.append(sliced_entry)
        sent_specs.append((frozenset(sliced_entry), sent_asset_keys, used_asset_placeholder))
    return {"items": sliced_items}, sent_specs


def _record(value: object) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _claim_fields(value: object) -> dict[str, object]:
    # Exclude Todo text and receipts from the member batch.
    source = _record(value)
    return {
        key: [
            {name: _record(row).get(name) for name in ("todo_id", "done", "claimed_by")}
            for row in source[key]
        ]
        for key in ("items", "first_open_items") if isinstance(source.get(key), list)
    }


def agent_lane_member_input(
    item: dict[str, Any], guard: dict[str, Any], agent_id: str,
) -> dict[str, Any]:
    profiles = _record(_record(item.get("coordination")).get("agent_profiles"))
    lane = _record(guard.get("agent_lane_next_action"))
    return {
        "profile": profiles.get(agent_id),
        "identity_profile": _record(guard.get("agent_identity")).get("agent_profile"),
        "handoff_mode": item.get("handoff_mode"),
        "lane": {key: lane.get(key) for key in (
            "agent_id", "todo_id", "claimed_by", "selected_by", "claim_required_before_work",
        )},
        "todos": _claim_fields(item.get("agent_todos")),
        "asset_todos": _claim_fields(_record(item.get("project_asset")).get("agent_todos")),
    }


def project_agent_lane_members(
    rows: list[dict[str, Any]], *, agent_id: str,
) -> list[dict[str, Any]]:
    if not rows:
        return []
    result = effect_runtime_result(
        "status.agent_lane_projection.members", {"agent_id": agent_id, "rows": rows},
    )
    members = _record(result).get("members")
    if not isinstance(members, list) or len(members) != len(rows) or any(
        not isinstance(member, dict) or member.get("agent_id") != agent_id for member in members
    ):
        raise RuntimeError("Invalid agent member projection batch")
    return members


def compact_agent_lane_status_payload_for_display(
    payload: dict[str, object], *, agent_id: str,
) -> None:
    safe_agent_id = str(agent_id or "").strip()
    if not safe_agent_id:
        return
    wire_attention_queue, sent_item_specs = _slice_attention_queue_for_wire(
        payload.get("attention_queue")
    )
    result = cast(
        dict[str, Any],
        effect_runtime_result(
            "status.agent_lane_projection.compact",
            {
                "agent_id": safe_agent_id,
                "attention_queue": wire_attention_queue,
                "run_history": _slice_run_history_for_wire(payload.get("run_history"), safe_agent_id),
                "agent_management_projection": _slice_agent_management_for_wire(
                    payload.get("agent_management_projection"), safe_agent_id
                ),
            },
        ),
    )
    updates = result.get("updates") if result.get("applied") else None
    if not isinstance(updates, dict):
        return
    if "attention_queue_items" in updates and isinstance(payload.get("attention_queue"), dict):
        queue = cast(dict[str, Any], payload["attention_queue"])
        raw_items = queue.get("items")
        if isinstance(raw_items, list):
            for idx, new_item in enumerate(updates["attention_queue_items"]):
                if idx < len(raw_items) and isinstance(raw_items[idx], dict) and isinstance(new_item, dict):
                    sent_keys, sent_asset_keys, used_asset_placeholder = (
                        sent_item_specs[idx]
                        if sent_item_specs is not None and idx < len(sent_item_specs)
                        else (None, None, False)
                    )
                    if sent_keys is None:
                        raw_items[idx].clear()
                        raw_items[idx].update(new_item)
                        continue
                    original_asset = raw_items[idx].get("project_asset")
                    for key in sent_keys:
                        if key in new_item:
                            raw_items[idx][key] = new_item[key]
                        else:
                            raw_items[idx].pop(key, None)
                    for key, value in new_item.items():
                        if key not in sent_keys:
                            raw_items[idx][key] = value
                    if (
                        sent_asset_keys is not None
                        and isinstance(original_asset, dict)
                        and isinstance(raw_items[idx].get("project_asset"), dict)
                    ):
                        new_asset = cast(dict[str, Any], raw_items[idx]["project_asset"])
                        merged_asset = dict(original_asset)
                        for asset_key in sent_asset_keys:
                            if asset_key in new_asset:
                                merged_asset[asset_key] = new_asset[asset_key]
                            else:
                                merged_asset.pop(asset_key, None)
                        for asset_key, asset_value in new_asset.items():
                            if used_asset_placeholder and asset_key == _EMPTY_PROJECT_ASSET_WIRE_PLACEHOLDER_KEY:
                                continue
                            if asset_key not in sent_asset_keys:
                                merged_asset[asset_key] = asset_value
                        raw_items[idx]["project_asset"] = merged_asset
    for key in ("run_history", "agent_management_projection", "agent_lane_status_payload_compaction"):
        if key in updates:
            payload[key] = updates[key]
