from __future__ import annotations

from typing import Any, cast

from ..agents.capability_gate import build_capability_gate
from ..effect_runtime import effect_runtime_projection_result
from ..todos.contract import TODO_TASK_CLASS_ADVANCEMENT, TODO_TASK_CLASS_MONITOR
from ..todos.summary_item import compact_todo_summary_items
from ..todos.todo_semantics import todo_item_task_class
from .work_lane import WORK_LANE_CONTRACT_SCHEMA_VERSION as WORK_LANE_CONTRACT_SCHEMA_VERSION

CAPABILITY_MONITOR_FALLBACK_SCHEMA_VERSION = "capability_skip_monitor_fallback_v0"
DEFAULT_MONITOR_ITEM_LIMIT = 1

_CAPABILITY_MONITOR_FALLBACK_METHOD = "work_item.capability_monitor_fallback.evaluate"
_CAPABILITY_MONITOR_FALLBACK_REQUEST_SCHEMA = (
    "work_item_capability_monitor_fallback_request_v0"
)


def _compact_monitor_items(
    items: list[dict[str, Any]],
    *,
    limit: int,
) -> list[dict[str, Any]]:
    return compact_todo_summary_items(
        [item for item in items[:limit] if isinstance(item, dict)],
        strip_text=True,
    )


def _safe_count(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _wire_scalar(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def build_capability_skip_monitor_fallback_contract(
    capability_gate: dict[str, Any] | None,
    agent_todo_summary: dict[str, Any] | None,
    *,
    monitor_item_limit: int = DEFAULT_MONITOR_ITEM_LIMIT,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Expose monitor work when unavailable advancement candidates would hide it.

    Capability skip means every visible advancement candidate is unavailable to
    the current agent. Current-agent monitor work still has a scheduler contract:
    repair missing monitor schedule metadata, attempt due monitor work, or keep a
    quiet monitor wait. Without this fallback, quota collapses to generic
    quiet_wait and stateful host loops may drift to the slowest backoff.
    """

    if not isinstance(capability_gate, dict) or capability_gate.get("action") != "skip":
        return None, None
    if not isinstance(agent_todo_summary, dict):
        return None, None
    monitor_items = (
        cast(list[Any], agent_todo_summary.get("monitor_open_items"))
        if isinstance(agent_todo_summary.get("monitor_open_items"), list)
        else []
    )
    if not monitor_items:
        return None, None

    blocked_candidates = (
        cast(list[Any], capability_gate.get("blocked_candidates"))
        if isinstance(capability_gate.get("blocked_candidates"), list)
        else []
    )
    blocked_candidate_classes = [
        task_class
        for item in blocked_candidates
        if isinstance(item, dict)
        and (task_class := todo_item_task_class(item))
        in (TODO_TASK_CLASS_ADVANCEMENT, TODO_TASK_CLASS_MONITOR)
    ]

    due_items = (
        cast(list[Any], agent_todo_summary.get("monitor_due_items"))
        if isinstance(agent_todo_summary.get("monitor_due_items"), list)
        else []
    )
    first_due = due_items[0] if due_items and isinstance(due_items[0], dict) else {}

    schedule_gap_items = (
        cast(list[Any], agent_todo_summary.get("monitor_schedule_gap_items"))
        if isinstance(agent_todo_summary.get("monitor_schedule_gap_items"), list)
        else []
    )
    first_gap = (
        schedule_gap_items[0]
        if schedule_gap_items and isinstance(schedule_gap_items[0], dict)
        else {}
    )

    response = effect_runtime_projection_result(
        _CAPABILITY_MONITOR_FALLBACK_METHOD,
        {
            "schema_version": _CAPABILITY_MONITOR_FALLBACK_REQUEST_SCHEMA,
            "operation": "build_fallback_contract",
            "capability_gate_action": "skip",
            "work_lane_schema_version": WORK_LANE_CONTRACT_SCHEMA_VERSION,
            "fallback_schema_version": CAPABILITY_MONITOR_FALLBACK_SCHEMA_VERSION,
            "blocked_candidate_classes": blocked_candidate_classes,
            "monitor_open_count": len(monitor_items),
            "monitor_due_count": _wire_scalar(agent_todo_summary.get("monitor_due_count")),
            "monitor_due_items_count": len(due_items),
            "first_due_todo_id": _wire_scalar(first_due.get("todo_id")),
            "first_due_next_due_at": _wire_scalar(first_due.get("next_due_at")),
            "monitor_schedule_gap_count": _wire_scalar(
                agent_todo_summary.get("monitor_schedule_gap_count")
            ),
            "monitor_schedule_gap_items_count": len(schedule_gap_items),
            "first_gap_todo_id": _wire_scalar(first_gap.get("todo_id")),
        },
    )
    if not response.get("matched"):
        return None, None
    contract = response.get("contract")
    fallback = response.get("fallback")
    if not isinstance(contract, dict) or not isinstance(fallback, dict):
        raise RuntimeError(
            "work_item.capability_monitor_fallback.evaluate returned invalid contract/fallback"
        )
    mode = response.get("mode")
    if mode == "due_monitor_attempt":
        contract["monitor_due_items"] = due_items[:monitor_item_limit]
    elif mode == "monitor_schedule_metadata_repair":
        contract["monitor_schedule_gap_items"] = schedule_gap_items[:monitor_item_limit]
    elif mode == "monitor_quiet_wait":
        contract["monitor_items"] = _compact_monitor_items(
            monitor_items,
            limit=monitor_item_limit,
        )
    return contract, fallback


def build_capability_gate_with_monitor_fallback(
    agent_todo_summary: dict[str, Any] | None,
    *,
    available_capabilities: list[str],
    agent_identity: dict[str, Any] | None = None,
    monitor_item_limit: int = DEFAULT_MONITOR_ITEM_LIMIT,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None, dict[str, Any] | None]:
    capability_gate = build_capability_gate(
        agent_todo_summary,
        available_capabilities=available_capabilities,
        agent_identity=agent_identity,
    )
    contract, fallback = build_capability_skip_monitor_fallback_contract(
        capability_gate,
        agent_todo_summary,
        monitor_item_limit=monitor_item_limit,
    )
    return capability_gate, contract, fallback
