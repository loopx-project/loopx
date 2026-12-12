"""Bind an ordinary registered watch to one native read-only observation window."""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from ...control_plane.runtime.time import now_utc
from ...control_plane.scheduler.monitor_todo import (
    monitor_next_due_at,
    monitor_todo_is_due,
    parse_monitor_timestamp,
)
from ...control_plane.todos.contract import normalize_todo_watch_only
from .managed_retry import Recover, retry_candidate
from .steward_monitor_turns import FOLLOWUP_TARGET_PREFIX, TARGET, monitor_turn_id


def watch_source(row: dict[str, Any], agent: str) -> dict[str, Any] | None:
    """Dedicated local watches, reports and native Steward presets keep their own adapters."""
    key = row.get("target_key")
    if (agent == "steward" or not isinstance(key, str) or not key or key == TARGET
            or key.startswith(("managed-session-watch.", FOLLOWUP_TARGET_PREFIX, "cadence_"))
            or row.get("action_kind") not in (None, "", "external_evidence_poll")
            or row.get("task_class") != "continuous_monitor" or row.get("claimed_by") != agent
            or row.get("status") != "open" or row.get("resume_ready") is False
            or normalize_todo_watch_only(row.get("watch_only")) is not True or not monitor_todo_is_due(row)):
        return None
    return {k: row.get(k) for k in ("todo_id", "target_key", "next_due_at", "cadence", "action_kind")}


def observation_window(
    store: Any, actor: Mapping[str, Any], source: dict[str, Any], *, recover: Recover | None = None,
) -> tuple[str | None, datetime | None]:
    """A verified retry stays in its window. Only a completed, no-effect wait opens another."""
    session = actor["session_id"]
    deadline = source["next_due_at"]
    while True:
        operation = monitor_turn_id({"todo_id": source["todo_id"], "next_due_at": deadline})
        turn = store.turn_for_client(session, "managed." + operation)
        if turn is None:
            return operation, None
        retry, turn = retry_candidate(store, actor, operation, turn, recover)
        if retry is not None:
            return retry, None
        request = turn.get("loopx_request") or {}
        result = (turn.get("response") or {}).get("native_loopx") or {}
        lineage = (result.get("receipt") or {}).get("lineage") or {}
        effects = result.get("effects") or {}
        if (turn.get("status") != "completed" or request.get("registered_watch") != source
                or request.get("actor") != actor or request.get("todo_id") != source["todo_id"]
                or result.get("status") != "stopped" or result.get("ok") is not True
                or result.get("result_kind") != "wait" or result.get("replayed")
                or not all(lineage.get(k) == actor.get(k) for k in ("goal_id", "agent_id"))
                or lineage.get("todo_id") != source["todo_id"] or effects.get("host_invoked") is not True
                or not all(effects.get(k) is False for k in ("state_written", "quota_spent", "scheduler_acknowledged"))
                or not source.get("cadence") or not parse_monitor_timestamp(turn.get("completed_at"))):
            return None, None
        # Derive the next check from the scheduler and the actual completion, never from a tick.
        # This is not a monitor-poll receipt. It cannot mark the Todo checked or spend a slot.
        next_due = monitor_next_due_at(generated_at=turn["completed_at"], cadence=source["cadence"])
        due, prior = parse_monitor_timestamp(next_due), parse_monitor_timestamp(deadline)
        if not due or not prior or due <= prior:
            return None, None
        if due > now_utc():
            return None, due
        deadline = next_due
