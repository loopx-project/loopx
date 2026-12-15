"""Thin Python adapter for TS-owned agent-lane status payload compaction."""
from __future__ import annotations

from typing import Any, cast

from ..effect_runtime import effect_runtime_result

AGENT_LANE_STATUS_PAYLOAD_COMPACTION_SCHEMA_VERSION = "agent_lane_status_payload_compaction_v0"
AGENT_LANE_STATUS_FRONTIER_COMPACTION_SCHEMA_VERSION = "agent_lane_goal_frontier_compaction_v0"
AGENT_LANE_STATUS_HISTORY_COMPACTION_SCHEMA_VERSION = "agent_lane_run_history_compaction_v0"
AGENT_LANE_STATUS_MANAGEMENT_COMPACTION_SCHEMA_VERSION = "agent_lane_management_compaction_v0"
AGENT_LANE_STATUS_GOAL_CHANNEL_COMPACTION_SCHEMA_VERSION = "agent_lane_goal_channel_compaction_v0"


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
