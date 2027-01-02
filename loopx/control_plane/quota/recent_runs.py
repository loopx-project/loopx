from __future__ import annotations

from typing import Any, cast

from ..effect_runtime import effect_runtime_projection_result
from ..todos.contract import normalize_todo_claimed_by
from ..work_items.autonomous_replan_obligation import run_history_agent_id
from ..work_items.progress_observation import _progress_turn_instance_id
from .monitor_poll import QUOTA_MONITOR_POLL_CLASSIFICATION


MONITOR_DEBT_UNCHANGED_TURN_THRESHOLD = 2
NON_WORK_RUN_CLASSIFICATIONS = {"state_refreshed"}

_QUOTA_RECENT_RUNS_METHOD = "quota.recent_runs.project"
_QUOTA_RECENT_RUNS_REQUEST_SCHEMA = "quota_recent_runs_request_v0"


def goal_latest_run(goal: dict[str, Any]) -> dict[str, Any]:
    """Return the latest run object for one goal, or an empty mapping."""

    latest_runs = (
        cast(list[Any], goal.get("latest_runs"))
        if isinstance(goal.get("latest_runs"), list)
        else []
    )
    if latest_runs and isinstance(latest_runs[0], dict):
        return latest_runs[0]
    return {}


def goal_latest_runs(
    status_payload: dict[str, Any], *, goal_id: str
) -> list[dict[str, Any]]:
    run_history = (
        cast(dict[str, Any], status_payload.get("run_history"))
        if isinstance(status_payload.get("run_history"), dict)
        else {}
    )
    goals = (
        cast(list[Any], run_history.get("goals"))
        if isinstance(run_history.get("goals"), list)
        else []
    )
    goal = next(
        (
            candidate
            for candidate in goals
            if isinstance(candidate, dict)
            and str(candidate.get("id") or "") == goal_id
        ),
        None,
    )
    if not isinstance(goal, dict):
        return []
    runs = (
        cast(list[Any], goal.get("latest_runs"))
        if isinstance(goal.get("latest_runs"), list)
        else []
    )
    return [run for run in runs if isinstance(run, dict)]


def _wire_run(run: dict[str, Any], *, include_delivery_fields: bool) -> dict[str, Any]:
    """Project only policy-relevant run fields before IPC to exclude arbitrary blobs."""
    wire: dict[str, Any] = {
        "classification": run.get("classification"),
        "material_change": run.get("material_change"),
        "health_check": run.get("health_check"),
        "generated_at": run.get("generated_at"),
        "todo_id": run.get("todo_id"),
        "target_key": run.get("target_key"),
        "raw_owner": normalize_todo_claimed_by(run.get("agent_id")),
        "history_owner": normalize_todo_claimed_by(run_history_agent_id(run)),
    }
    monitor_event = run.get("monitor_event")
    if isinstance(monitor_event, dict):
        wire_event: dict[str, Any] = {}
        for field in ("material_change", "monitor_mode", "todo_id", "target_key"):
            if field in monitor_event:
                wire_event[field] = monitor_event[field]
        wire["monitor_event"] = wire_event

    if include_delivery_fields:
        wire["delivery_outcome"] = run.get("delivery_outcome")
        wire["progress_turn_instance_id"] = _progress_turn_instance_id(run)
        checkpoint = run.get("vision_checkpoint")
        if isinstance(checkpoint, dict):
            wire_cp: dict[str, Any] = {
                "agent_id": checkpoint.get("agent_id"),
                "schema_version": checkpoint.get("schema_version"),
            }
            if "delivery_boundary" in checkpoint:
                wire_cp["delivery_boundary"] = checkpoint["delivery_boundary"]
            wire["vision_checkpoint"] = wire_cp
        vision = run.get("agent_vision")
        if isinstance(vision, dict) and isinstance(vision.get("path_delta"), dict):
            wire["agent_vision"] = {
                "agent_id": vision.get("agent_id"),
                "path_delta": vision["path_delta"],
            }
    return wire


def _run_is_unchanged_monitor_observation(run: dict[str, Any]) -> bool:
    if str(run.get("classification") or "") != QUOTA_MONITOR_POLL_CLASSIFICATION:
        return False
    monitor_event = (
        cast(dict[str, Any], run.get("monitor_event"))
        if isinstance(run.get("monitor_event"), dict)
        else {}
    )
    if (
        monitor_event.get("material_change") is True
        or run.get("material_change") is True
    ):
        return False
    monitor_mode = str(monitor_event.get("monitor_mode") or "").strip()
    if monitor_mode:
        return (
            monitor_mode.endswith("_observed_without_material_transition")
            or monitor_mode == "monitor_quiet_until_material_transition"
        )
    health_check = str(run.get("health_check") or "").strip().lower()
    return (
        "monitor observation unchanged" in health_check
        or "monitor-only poll unchanged" in health_check
    )


def consecutive_unchanged_monitor_observations(
    status_payload: dict[str, Any],
    *,
    goal_id: str,
    agent_id: str | None = None,
    scan_limit: int = 12,
) -> list[dict[str, Any]]:
    """Return the latest consecutive unchanged monitor-only work turns."""

    runs = goal_latest_runs(status_payload, goal_id=goal_id)
    if not runs:
        return []
    safe_agent_id = normalize_todo_claimed_by(agent_id)
    response = effect_runtime_projection_result(
        _QUOTA_RECENT_RUNS_METHOD,
        {
            "schema_version": _QUOTA_RECENT_RUNS_REQUEST_SCHEMA,
            "operation": "consecutive_unchanged_monitor_observations",
            "runs": [_wire_run(run, include_delivery_fields=False) for run in runs],
            "agent_id": safe_agent_id,
            "scan_limit": int(scan_limit),
        },
    )
    observations = response.get("observations")
    if not isinstance(observations, list):
        raise RuntimeError(
            "quota.recent_runs.project(consecutive_unchanged_monitor_observations) "
            "returned non-list observations"
        )
    return cast(list[dict[str, Any]], observations)


def build_monitor_debt_arbitration(
    status_payload: dict[str, Any],
    *,
    goal_id: str,
    agent_id: str | None = None,
    threshold: int = MONITOR_DEBT_UNCHANGED_TURN_THRESHOLD,
) -> dict[str, Any]:
    runs = goal_latest_runs(status_payload, goal_id=goal_id)
    safe_agent_id = normalize_todo_claimed_by(agent_id)
    response = effect_runtime_projection_result(
        _QUOTA_RECENT_RUNS_METHOD,
        {
            "schema_version": _QUOTA_RECENT_RUNS_REQUEST_SCHEMA,
            "operation": "build_monitor_debt_arbitration",
            "runs": [_wire_run(run, include_delivery_fields=False) for run in runs],
            "agent_id": safe_agent_id,
            "threshold": max(1, int(threshold)),
        },
    )
    arbitration = response.get("arbitration")
    if not isinstance(arbitration, dict):
        raise RuntimeError(
            "quota.recent_runs.project(build_monitor_debt_arbitration) "
            "returned non-object arbitration"
        )
    return arbitration


def agent_delivery_history(
    runs: list[dict[str, Any]],
    agent_id: str,
    *,
    scan_limit: int = 12,
) -> tuple[dict[str, Any] | None, list[str]]:
    """Return the immediate continuity anchor and newest-first progress per Turn."""

    if not runs:
        return None, []
    response = effect_runtime_projection_result(
        _QUOTA_RECENT_RUNS_METHOD,
        {
            "schema_version": _QUOTA_RECENT_RUNS_REQUEST_SCHEMA,
            "operation": "agent_delivery_history",
            "runs": [
                _wire_run(run, include_delivery_fields=True)
                for run in runs
                if isinstance(run, dict)
            ],
            "agent_id": agent_id,
            "scan_limit": int(scan_limit),
        },
    )
    anchor = response.get("anchor")
    progress = response.get("progress")
    if (anchor is not None and not isinstance(anchor, dict)) or not isinstance(
        progress, list
    ):
        raise RuntimeError(
            "quota.recent_runs.project(agent_delivery_history) returned invalid payload"
        )
    return cast(dict[str, Any] | None, anchor), cast(list[str], progress)


def recent_external_monitor_observation_unchanged(
    status_payload: dict[str, Any],
    *,
    goal_id: str,
    agent_id: str | None = None,
    scan_limit: int = 8,
) -> dict[str, Any] | None:
    runs = goal_latest_runs(status_payload, goal_id=goal_id)
    if not runs:
        return None
    response = effect_runtime_projection_result(
        _QUOTA_RECENT_RUNS_METHOD,
        {
            "schema_version": _QUOTA_RECENT_RUNS_REQUEST_SCHEMA,
            "operation": "recent_external_monitor_observation_unchanged",
            "runs": [_wire_run(run, include_delivery_fields=False) for run in runs],
            "agent_id": normalize_todo_claimed_by(agent_id),
            "scan_limit": int(scan_limit),
        },
    )
    observation = response.get("observation")
    if observation is not None and not isinstance(observation, dict):
        raise RuntimeError(
            "quota.recent_runs.project(recent_external_monitor_observation_unchanged) "
            "returned invalid observation"
        )
    return cast(dict[str, Any] | None, observation)


def latest_unchanged_monitor_observation(
    status_payload: dict[str, Any],
    *,
    goal_id: str,
    agent_id: str | None = None,
) -> dict[str, Any] | None:
    """Return an unchanged monitor poll only when it is the latest work event."""

    runs = goal_latest_runs(status_payload, goal_id=goal_id)
    if not runs:
        return None
    response = effect_runtime_projection_result(
        _QUOTA_RECENT_RUNS_METHOD,
        {
            "schema_version": _QUOTA_RECENT_RUNS_REQUEST_SCHEMA,
            "operation": "latest_unchanged_monitor_observation",
            "runs": [_wire_run(run, include_delivery_fields=False) for run in runs],
            "agent_id": normalize_todo_claimed_by(agent_id),
        },
    )
    observation = response.get("observation")
    if observation is not None and not isinstance(observation, dict):
        raise RuntimeError(
            "quota.recent_runs.project(latest_unchanged_monitor_observation) "
            "returned invalid observation"
        )
    return cast(dict[str, Any] | None, observation)
