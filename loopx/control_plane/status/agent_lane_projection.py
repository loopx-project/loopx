"""Transport for TypeScript-owned agent membership and status compaction."""
from __future__ import annotations

from typing import Any, cast

from ..effect_runtime import effect_runtime_result

AGENT_LANE_STATUS_PAYLOAD_COMPACTION_SCHEMA_VERSION = "agent_lane_status_payload_compaction_v0"
AGENT_LANE_STATUS_FRONTIER_COMPACTION_SCHEMA_VERSION = "agent_lane_goal_frontier_compaction_v0"
AGENT_LANE_STATUS_HISTORY_COMPACTION_SCHEMA_VERSION = "agent_lane_run_history_compaction_v0"
AGENT_LANE_STATUS_MANAGEMENT_COMPACTION_SCHEMA_VERSION = "agent_lane_management_compaction_v0"
AGENT_LANE_STATUS_GOAL_CHANNEL_COMPACTION_SCHEMA_VERSION = "agent_lane_goal_channel_compaction_v0"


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
    result = cast(
        dict[str, Any],
        effect_runtime_result(
            "status.agent_lane_projection.compact",
            {
                "agent_id": safe_agent_id,
                "attention_queue": payload.get("attention_queue"),
                "run_history": payload.get("run_history"),
                "agent_management_projection": payload.get("agent_management_projection"),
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
                    raw_items[idx].clear()
                    raw_items[idx].update(new_item)
    for key in ("run_history", "agent_management_projection", "agent_lane_status_payload_compaction"):
        if key in updates:
            payload[key] = updates[key]
