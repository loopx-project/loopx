"""Python facade for TypeScript-owned agent-scoped evidence history.

Public-safety compaction stays owned here via ``public_safe_compact_text`` and
is deferred strictly to the top-K winners selected by TypeScript; read-receipt
projection, rollout/history filtering, UTC chronology sorting,
``other_agent_frontier_v0`` selection, and ledger pagination are owned by
``agent_evidence_history_policy.ts`` under ``runtime.agent_evidence_history.project``.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from enum import Enum
from typing import Any

from ..effect_runtime import effect_runtime_projection_result
from .public_safety import public_safe_compact_text
from .time import parse_timestamp

SCHEMA_VERSION = "agent_scoped_evidence_log_v0"
READ_RECEIPT_SCHEMA_VERSION = "evidence_log_read_receipt_v0"
MAX_PROJECTED_READ_RECEIPTS = 12

AGENT_EVIDENCE_HISTORY_POLICY_METHOD = "runtime.agent_evidence_history.project"
AGENT_EVIDENCE_HISTORY_POLICY_REQUEST_SCHEMA = (
    "agent_evidence_history_policy_request_v0"
)
AGENT_EVIDENCE_HISTORY_POLICY_RESULT_SCHEMA = (
    "agent_evidence_history_policy_result_v0"
)

_ROLLOUT_STRING_KEYS = (
    "status", "agent_id", "todo_id", "classification",
    "delivery_outcome", "case_id", "run_id",
)
_ROLLOUT_DICT_KEYS = ("lane", "state_transition", "causality", "code_refs", "handoff")
_RUN_STRING_KEYS = (
    "goal_id", "agent_id", "agent_lane", "classification",
    "delivery_outcome", "delivery_batch_scale", "progress_scope", "health_check",
)


def _unwrap(value: Any) -> Any:
    return value.value if isinstance(value, Enum) else value


def _compact_text(value: Any, *, limit: int = 220) -> str | None:
    return public_safe_compact_text(_unwrap(value), limit=limit)


def _wire_json(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(key): _wire_json(entry) for key, entry in value.items()}
    if isinstance(value, (list, tuple)):
        return [_wire_json(entry) for entry in value]
    if isinstance(value, (set, frozenset)):
        items = [_wire_json(entry) for entry in value]
        return sorted(items, key=lambda item: (type(item).__name__, str(item)))
    raw = _unwrap(value)
    if raw is None or isinstance(raw, (bool, int, float, str)):
        return str(raw) if isinstance(raw, float) and not math.isfinite(raw) else raw
    return str(raw)


def _safe_rollout_event_row(event: Mapping[str, Any]) -> dict[str, Any]:
    row: dict[str, Any] = {
        "source": "rollout_event_log",
        "recorded_at": _wire_json(event.get("recorded_at")),
        "event_id": _wire_json(event.get("event_id")),
        "event_kind": _wire_json(event.get("event_kind")),
    }
    for key in _ROLLOUT_STRING_KEYS:
        safe = _compact_text(event.get(key), limit=180)
        if safe:
            row[key] = safe
    summary = _compact_text(event.get("summary"), limit=360)
    if summary:
        row["summary"] = summary
    for key in _ROLLOUT_DICT_KEYS:
        value = event.get(key)
        if isinstance(value, dict):
            row[key] = _wire_json(value)
    return row


def _safe_run_history_row(run: Mapping[str, Any]) -> dict[str, Any]:
    generated_at = _wire_json(run.get("generated_at"))
    row: dict[str, Any] = {
        "source": "run_history",
        "recorded_at": generated_at,
        "run_ref": generated_at,
    }
    for key in _RUN_STRING_KEYS:
        safe = _compact_text(run.get(key), limit=260 if key == "health_check" else 180)
        if safe:
            row[key] = safe
    action = _compact_text(run.get("recommended_action"), limit=360)
    if action:
        row["recommended_action"] = action
    return row


def _wire_receipt_event(event: Mapping[str, Any]) -> dict[str, Any]:
    raw_details = event.get("details")
    details: Mapping[str, Any] = raw_details if isinstance(raw_details, Mapping) else {}
    wire_details: dict[str, Any] = {
        "command": _compact_text(details.get("command"), limit=500),
        "mode": _compact_text(details.get("mode"), limit=40),
        "since": _compact_text(details.get("since"), limit=80),
        "event_kinds": _compact_text(details.get("event_kinds"), limit=240),
        "error": _compact_text(details.get("error"), limit=240),
        "required_read_id": _compact_text(details.get("required_read_id"), limit=180),
    }
    for key in ("limit", "history_limit", "rollout_limit"):
        val = details.get(key)
        if isinstance(val, int) and not isinstance(val, bool) and val >= 0:
            wire_details[key] = val
    return {
        "event_kind": str(_unwrap(event.get("event_kind")) or ""),
        "status": str(_unwrap(event.get("status")) or ""),
        "goal_id": _compact_text(event.get("goal_id"), limit=180),
        "agent_id": _compact_text(event.get("agent_id"), limit=180),
        "event_id": _compact_text(event.get("event_id"), limit=180),
        "recorded_at": _compact_text(event.get("recorded_at"), limit=80),
        "todo_id": _compact_text(event.get("todo_id"), limit=180),
        "details": wire_details,
    }


def _wire_rollout_event_key(
    event: Mapping[str, Any],
    *,
    include_todo_fields: bool = True,
) -> dict[str, Any]:
    row: dict[str, Any] = {
        "recorded_at": _wire_json(event.get("recorded_at")),
        "event_kind": _wire_json(event.get("event_kind")),
        "raw_agent_id": str(_unwrap(event.get("agent_id")) or ""),
    }
    if include_todo_fields:
        row["raw_todo_id"] = str(_unwrap(event.get("todo_id")) or "")
    return row


def _wire_history_run_key(
    run: Mapping[str, Any],
    *,
    safe_agent_cache: dict[str, str | None],
    include_todo_fields: bool = True,
) -> dict[str, Any]:
    raw_agent = run.get("agent_id")
    if isinstance(raw_agent, str):
        if raw_agent in safe_agent_cache:
            other_agent = safe_agent_cache[raw_agent]
        else:
            other_agent = _compact_text(raw_agent, limit=120)
            safe_agent_cache[raw_agent] = other_agent
    else:
        other_agent = _compact_text(raw_agent, limit=120)
    row: dict[str, Any] = {
        "generated_at": _wire_json(run.get("generated_at")),
        "raw_goal_id": str(_unwrap(run.get("goal_id")) or ""),
        "raw_agent_id": str(_unwrap(raw_agent) or ""),
        "other_agent_id": other_agent,
    }
    if include_todo_fields:
        row["raw_todo_id"] = str(_unwrap(run.get("todo_id")) or "")
        row["raw_classification"] = _wire_json(run.get("classification"))
        row["raw_recommended_action"] = _wire_json(run.get("recommended_action"))
        row["raw_health_check"] = _wire_json(run.get("health_check"))
    return row


def _invoke_policy(operation: str, payload: dict[str, Any]) -> dict[str, Any]:
    response = effect_runtime_projection_result(
        AGENT_EVIDENCE_HISTORY_POLICY_METHOD,
        {
            "schema_version": AGENT_EVIDENCE_HISTORY_POLICY_REQUEST_SCHEMA,
            "operation": operation,
            **payload,
        },
    )
    if (
        not isinstance(response, dict)
        or response.get("schema_version")
        != AGENT_EVIDENCE_HISTORY_POLICY_RESULT_SCHEMA
    ):
        raise RuntimeError(
            "Invalid TypeScript agent evidence history policy response"
        )
    return response


def evidence_log_read_receipt(event: Mapping[str, Any]) -> dict[str, Any] | None:
    """Project one durable public-safe evidence-log read receipt."""
    receipt = _invoke_policy("read_receipt", {"event": _wire_receipt_event(event)}).get(
        "receipt"
    )
    if receipt is not None and not isinstance(receipt, dict):
        raise RuntimeError("Invalid TypeScript read receipt policy response")
    return receipt


def project_evidence_log_read_receipts(
    events: Iterable[Mapping[str, Any]],
    *,
    limit: int = MAX_PROJECTED_READ_RECEIPTS,
) -> list[dict[str, Any]]:
    """Project and chronologically rank evidence-log read receipts in O(1) RPC."""
    wire_events = [_wire_receipt_event(event) for event in events]
    receipts = _invoke_policy(
        "project_read_receipts", {"events": wire_events, "limit": max(0, int(limit))}
    ).get("receipts")
    if not isinstance(receipts, list) or any(not isinstance(r, dict) for r in receipts):
        raise RuntimeError("Invalid TypeScript read receipts policy response")
    return receipts


def goal_history_runs(
    history_payload: Mapping[str, Any],
    goal_id: str,
) -> list[dict[str, Any]]:
    """Select compact history rows for one goal from either supported history shape."""
    if history_payload.get("ok") is False:
        raise ValueError("history source failed")
    if "goals" in history_payload:
        goals = history_payload["goals"]
        if not isinstance(goals, list) or any(not isinstance(goal, Mapping) for goal in goals):
            raise ValueError("history.goals must be an array of objects")
        for goal in goals:
            if str(goal.get("id") or "") == goal_id:
                runs = goal.get("latest_runs")
                break
        else:
            return []
    elif "runs" in history_payload:
        runs = history_payload["runs"]
    else:
        raise ValueError("history source is missing goals/runs")
    if not isinstance(runs, list) or any(not isinstance(row, Mapping) for row in runs):
        raise ValueError("history runs must be an array of objects")
    return [dict(row) for row in runs if row.get("goal_id", goal_id) == goal_id]


def build_agent_scoped_evidence_log(
    *,
    goal_id: str,
    agent_id: str,
    rollout_events: Iterable[Mapping[str, Any]],
    history_runs: Iterable[Mapping[str, Any]],
    todo_id: str | None = None,
    since: str | None = None,
    event_kinds: Iterable[str] | None = None,
    limit: int = 24,
) -> dict[str, Any]:
    """Build a public-safe, agent-scoped ledger for replan and handoff reads."""
    safe_goal_id = _compact_text(goal_id, limit=180)
    safe_agent_id = _compact_text(agent_id, limit=180)
    if not safe_goal_id:
        raise ValueError("goal_id is required")
    if not safe_agent_id:
        raise ValueError("agent_id is required")
    safe_todo_id = _compact_text(todo_id, limit=180) if todo_id else None
    since_dt = parse_timestamp(since)
    if since and since_dt is None:
        raise ValueError(f"invalid --since timestamp: {since}")
    wire_kinds = [str(_unwrap(kind)) for kind in (event_kinds or ()) if kind]

    rollout_list: Sequence[Mapping[str, Any]] = (
        rollout_events
        if isinstance(rollout_events, Sequence)
        else [dict(event) for event in rollout_events]
    )
    run_list: Sequence[Mapping[str, Any]] = (
        history_runs
        if isinstance(history_runs, Sequence)
        else [dict(run) for run in history_runs]
    )
    include_todo_fields = safe_todo_id is not None
    safe_agent_cache: dict[str, str | None] = {}
    selected = _invoke_policy(
        "build_evidence_log",
        {
            "goal_id": safe_goal_id,
            "agent_id": safe_agent_id,
            "todo_id": safe_todo_id,
            "since": since if since_dt else None,
            "event_kinds": wire_kinds,
            "limit": max(0, int(limit)),
            "select_only": True,
            "rollout_events": [
                _wire_rollout_event_key(e, include_todo_fields=include_todo_fields)
                for e in rollout_list
            ],
            "history_runs": [
                _wire_history_run_key(
                    r,
                    safe_agent_cache=safe_agent_cache,
                    include_todo_fields=include_todo_fields,
                )
                for r in run_list
            ],
        },
    ).get("log")
    if not isinstance(selected, dict):
        raise RuntimeError("Invalid TypeScript agent evidence log policy response")

    selected_ledger = selected.pop("selected_ledger", [])
    selected_frontier = selected.pop("selected_frontier", [])
    ledger_rows = [
        _safe_rollout_event_row(rollout_list[entry["index"]])
        if entry["source"] == "rollout_event_log"
        else _safe_run_history_row(run_list[entry["index"]])
        for entry in selected_ledger
    ]
    frontier_rows: list[dict[str, Any]] = []
    for winner in selected_frontier:
        row = _safe_run_history_row(run_list[winner["index"]])
        row["agent_id"] = winner["agent_id"]
        frontier_rows.append(row)

    selected["ledger"] = ledger_rows
    selected["other_agent_frontier"] = {
        "schema_version": "other_agent_frontier_v0",
        "policy": "goal_frontier_only",
        "item_count": len(frontier_rows),
        "items": frontier_rows,
    }
    return selected


def build_agent_scoped_evidence_logs_batch(
    *,
    goal_id: str,
    agent_ids: Iterable[str],
    rollout_events: Iterable[Mapping[str, Any]],
    history_runs: Iterable[Mapping[str, Any]],
    todo_id: str | None = None,
    since: str | None = None,
    event_kinds: Iterable[str] | None = None,
    limit: int = 24,
) -> dict[str, dict[str, Any]]:
    """Build agent-scoped evidence logs for many peers in one O(1) runtime crossing."""
    raw_peers = list(agent_ids)
    if not raw_peers:
        return {}
    safe_goal_id = _compact_text(goal_id, limit=180)
    if not safe_goal_id:
        raise ValueError("goal_id is required")
    peer_map: list[tuple[str, str]] = []
    unique_safe_agents: list[str] = []
    seen_safe_agents: set[str] = set()
    for peer in raw_peers:
        safe_agent = _compact_text(peer, limit=180)
        if not safe_agent:
            raise ValueError("agent_id is required")
        peer_map.append((peer, safe_agent))
        if safe_agent not in seen_safe_agents:
            seen_safe_agents.add(safe_agent)
            unique_safe_agents.append(safe_agent)
    safe_todo_id = _compact_text(todo_id, limit=180) if todo_id else None
    since_dt = parse_timestamp(since)
    if since and since_dt is None:
        raise ValueError(f"invalid --since timestamp: {since}")
    wire_kinds = [str(_unwrap(kind)) for kind in (event_kinds or ()) if kind]

    rollout_list: Sequence[Mapping[str, Any]] = (
        rollout_events
        if isinstance(rollout_events, Sequence)
        else [dict(event) for event in rollout_events]
    )
    run_list: Sequence[Mapping[str, Any]] = (
        history_runs
        if isinstance(history_runs, Sequence)
        else [dict(run) for run in history_runs]
    )
    include_todo_fields = safe_todo_id is not None
    safe_agent_cache: dict[str, str | None] = {}
    response = _invoke_policy(
        "build_evidence_logs_batch",
        {
            "goal_id": safe_goal_id,
            "agent_ids": unique_safe_agents,
            "todo_id": safe_todo_id,
            "since": since if since_dt else None,
            "event_kinds": wire_kinds,
            "limit": max(0, int(limit)),
            "select_only": True,
            "compact_batch": True,
            "rollout_events": [
                _wire_rollout_event_key(e, include_todo_fields=include_todo_fields)
                for e in rollout_list
            ],
            "history_runs": [
                _wire_history_run_key(
                    r,
                    safe_agent_cache=safe_agent_cache,
                    include_todo_fields=include_todo_fields,
                )
                for r in run_list
            ],
        },
    )
    shared_envelope = response.get("shared_envelope")
    logs_by_agent = response.get("logs_by_agent")
    if not isinstance(shared_envelope, dict) or not isinstance(logs_by_agent, dict):
        raise RuntimeError(
            "Invalid TypeScript batch agent evidence logs policy response"
        )
    shared_event_kinds = list(shared_envelope.get("event_kinds") or ())
    shared_source_refs = list(shared_envelope.get("source_refs") or ())
    shared_boundary = (
        dict(shared_envelope["boundary"])
        if isinstance(shared_envelope.get("boundary"), Mapping)
        else {}
    )

    rollout_row_cache: dict[int, dict[str, Any]] = {}
    run_row_cache: dict[int, dict[str, Any]] = {}

    def _rollout_row(index: int) -> dict[str, Any]:
        cached = rollout_row_cache.get(index)
        if cached is None:
            cached = _safe_rollout_event_row(rollout_list[index])
            rollout_row_cache[index] = cached
        return dict(cached)

    def _run_row(index: int) -> dict[str, Any]:
        cached = run_row_cache.get(index)
        if cached is None:
            cached = _safe_run_history_row(run_list[index])
            run_row_cache[index] = cached
        return dict(cached)

    materialized: dict[str, dict[str, Any]] = {}
    for safe_agent in unique_safe_agents:
        selected = logs_by_agent.get(safe_agent)
        if not isinstance(selected, dict):
            raise RuntimeError(
                "Invalid TypeScript batch agent evidence logs policy response"
            )
        selected_ledger = selected.get("selected_ledger", [])
        selected_frontier = selected.get("selected_frontier", [])
        ledger_rows = [
            _rollout_row(entry[1]) if entry[0] == 0 else _run_row(entry[1])
            for entry in selected_ledger
        ]
        frontier_rows: list[dict[str, Any]] = []
        for winner in selected_frontier:
            row = _run_row(winner[0])
            row["agent_id"] = winner[1]
            frontier_rows.append(row)
        materialized[safe_agent] = {
            "ok": shared_envelope.get("ok", True),
            "schema_version": shared_envelope.get("schema_version", SCHEMA_VERSION),
            "mode": shared_envelope.get("mode", "thin"),
            "goal_id": shared_envelope.get("goal_id", safe_goal_id),
            "agent_id": safe_agent,
            "todo_id": shared_envelope.get("todo_id"),
            "since": shared_envelope.get("since"),
            "event_kinds": list(shared_event_kinds),
            "limit": shared_envelope.get("limit"),
            "matched_count": selected.get("matched_count"),
            "ledger_count": selected.get("ledger_count"),
            "truncated": selected.get("truncated"),
            "source_refs": list(shared_source_refs),
            "rollout_event_count": selected.get("rollout_event_count"),
            "run_history_ref_count": selected.get("run_history_ref_count"),
            "boundary": dict(shared_boundary),
            "ledger": ledger_rows,
            "other_agent_frontier": {
                "schema_version": "other_agent_frontier_v0",
                "policy": "goal_frontier_only",
                "item_count": len(frontier_rows),
                "items": frontier_rows,
            },
        }

    return {peer: materialized[safe_agent] for peer, safe_agent in peer_map}
