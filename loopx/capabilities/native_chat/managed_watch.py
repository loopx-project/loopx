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
from ...control_plane.turn_driver.loop_controller import ScheduledTurnCheck, scheduled_turn_followups
from .managed_retry import _journal_observation, completed_native_execution, recovery_probe, retry_candidate
from .steward_followup_reconcile import has_steward_delivery_output
from .steward_monitor_turns import ADVANCEMENT_ATTEMPT_SUFFIXES, FOLLOWUP_TARGET_PREFIX, TARGET, monitor_turn_id


def watch_source(row: dict[str, Any], agent: str) -> dict[str, Any] | None:
    """Dedicated local watches, reports and native Steward presets keep their own adapters."""
    key = row.get("target_key")
    if (agent == "steward" or not isinstance(key, str) or not key or key == TARGET
            or key.startswith(("managed-session-watch.", FOLLOWUP_TARGET_PREFIX, "cadence_"))
            or row.get("action_kind") not in (None, "", "external_evidence_poll", "monitor")
            or row.get("task_class") != "continuous_monitor" or row.get("claimed_by") != agent
            or row.get("status") != "open" or row.get("resume_ready") is False
            or normalize_todo_watch_only(row.get("watch_only")) is not True or not monitor_todo_is_due(row)):
        return None
    return {k: row.get(k) for k in ("todo_id", "target_key", "next_due_at", "cadence", "action_kind")}


def _observation(
    service: Any, actor: dict[str, Any], source: dict[str, Any], operation: str, turn: Mapping[str, Any],
) -> ScheduledTurnCheck | None:
    result = completed_native_execution(turn)
    client = turn.get("client_turn_id")
    if (not result or not isinstance(client, str) or turn.get("session_id") != actor["session_id"]
            or client not in {"managed." + operation + suffix for suffix in ADVANCEMENT_ATTEMPT_SUFFIXES}
            or turn.get("origin") != "native_loopx" or turn.get("loopx_execution") is not True
            # An older native watch may have a recorded quiet stop before
            # the automatic bit existed. A failed host needs explicit proof.
            or turn.get("_automatic_continuation", result.get("result_kind") == "wait") is not True
            or any(result.get(key) is not None and not isinstance(result[key], Mapping)
                   for key in ("agent_selection", "settlement_result", "scheduler"))
            or has_steward_delivery_output(turn)):
        return None
    expected = service._request(actor["session_id"], actor["agent_id"], client.removeprefix("managed."), source["todo_id"])
    if expected["actor"] != actor or turn.get("loopx_request") != {**expected, "registered_watch": source}:
        return None
    facts: dict[str, Any] = {"source": source, "host": expected["host"]}
    if (result.get("result_kind") == "host_failure"
            or (result.get("result_kind") == "validation_failed"
                and result.get("validation_stage") == "host_result_contract")):
        facts["journal"] = _journal_observation(service.controller, actor, turn, result, watch=True)
    elif (
        result.get("result_kind") == "wait"
        and isinstance(result.get("effects"), Mapping)
        and result["effects"].get("state_written") is True
    ):
        facts["journal"] = _journal_observation(service.controller, actor, turn, result)
    return ScheduledTurnCheck(result, watch_observation=facts)


def observation_window(
    service: Any, actor: dict[str, Any], source: dict[str, Any], guard: Mapping[str, Any],
) -> tuple[str | None, datetime | None]:
    """A retry stays in the original window. Only a fresh window can start a new observation."""
    store, session = service.store, actor["session_id"]
    deadline = source["next_due_at"]
    recover = recovery_probe(service, actor, todo_id=source["todo_id"], watch=source)
    while True:
        checks: list[ScheduledTurnCheck] = []
        candidate, due = None, None
        for _ in range(16):
            operation = monitor_turn_id({"todo_id": source["todo_id"], "next_due_at": deadline})
            turn = store.turn_for_client(session, "managed." + operation)
            if turn is None:
                candidate = operation
                break
            candidate, turn = retry_candidate(store, actor, operation, turn, recover)
            if candidate:
                break
            check = _observation(service, actor, source, operation, turn)
            if not check or not source.get("cadence") or not parse_monitor_timestamp(turn.get("completed_at")):
                return None, None
            checks.append(check)
            # Never mark a failed or quiet observation as polled. The existing
            # scheduler owns the cadence, measured from the actual end.
            next_due = monitor_next_due_at(generated_at=turn["completed_at"], cadence=source["cadence"])
            due, prior = parse_monitor_timestamp(next_due), parse_monitor_timestamp(deadline)
            if not due or not prior or due <= prior:
                return None, None
            if due > now_utc():
                break
            deadline, due = next_due, None
        results = scheduled_turn_followups(guard, checks, actor=actor)
        if len(results) != len(checks) or any(row.get("next_window") is not True for row in results):
            return None, None
        if candidate or due:
            return candidate, due
