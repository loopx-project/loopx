"""Thin Python adapter delegating repair-delta validation and contracts to TypeScript."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any, cast

from ..effect_runtime import effect_runtime_projection_result

REPAIR_DELTA_PRIOR_RUN_WINDOW = 20

REPAIR_DELTA_KIND_CHOICES = (
    "effective_action",
    "interaction_contract",
    "runnable_todo_set",
    "user_gate",
    "blocker",
    "successor_or_supersede",
    "capability_gate",
    "monitor_target",
    "active_state_next_action",
    "goal_vision_patch",
    "goal_boundary_projection",
    "no_followup",
    "watch_lane_continuation",
    "exploration_exhausted",
)
REPAIR_DELTA_CONTRACT_SCHEMA_VERSION = "repair_delta_contract_v0"

FRONTIER_REPLAN_ACK_DELTA_KINDS = frozenset(
    {
        "active_state_next_action",
        "blocker",
        "goal_vision_patch",
        "no_followup",
        "runnable_todo_set",
        "successor_or_supersede",
        "watch_lane_continuation",
        "exploration_exhausted",
    }
)

# These deltas change the executable or terminal frontier. Watch/readback-only
# deltas may acknowledge a replan, but they do not by themselves prove an
# accountable delivery that may consume quota.
ACCOUNTABLE_REPLAN_DELTA_KINDS = frozenset(
    {
        "blocker",
        "capability_gate",
        "goal_boundary_projection",
        "goal_vision_patch",
        "no_followup",
        "runnable_todo_set",
        "successor_or_supersede",
        "exploration_exhausted",
    }
)


def _json_safe(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Mapping):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


def _project_newest_first_runs(
    newest_first_runs: Iterable[Mapping[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Bound newest_first_runs to the 20-run stall window and minimal TS fields."""
    projected: list[dict[str, Any]] = []
    for run in newest_first_runs or ():
        if not isinstance(run, Mapping):
            continue
        entry: dict[str, Any] = {"agent_id": _json_safe(run.get("agent_id"))}
        ack = run.get("autonomous_replan_ack")
        delta = ack.get("delta_contract") if isinstance(ack, Mapping) else None
        raw_evidence = (
            delta.get("auto_evidence") if isinstance(delta, Mapping) else None
        )
        if isinstance(raw_evidence, (list, tuple)):
            blocker_evidence = [
                {
                    "kind": "blocker",
                    "stall_fingerprint": _json_safe(item.get("stall_fingerprint")),
                    "runnable_todo_ids": _json_safe(item.get("runnable_todo_ids")),
                    "direction_signatures": _json_safe(
                        item.get("direction_signatures")
                    ),
                }
                for item in raw_evidence
                if isinstance(item, Mapping) and item.get("kind") == "blocker"
            ]
            if blocker_evidence:
                entry["autonomous_replan_ack"] = {
                    "delta_contract": {"auto_evidence": blocker_evidence}
                }
        projected.append(entry)
        if len(projected) >= REPAIR_DELTA_PRIOR_RUN_WINDOW:
            break
    return projected


def normalize_repair_delta_kinds(values: Iterable[str] | None) -> list[str]:
    normalized: list[str] = []
    seen: set[str] = set()
    allowed = set(REPAIR_DELTA_KIND_CHOICES)
    for value in values or []:
        item = str(value or "").strip()
        if not item:
            continue
        if item not in allowed:
            raise ValueError(
                "repair_delta_kind must be one of: "
                + ", ".join(REPAIR_DELTA_KIND_CHOICES)
            )
        if item in seen:
            continue
        seen.add(item)
        normalized.append(item)
    return normalized


def repair_delta_kinds_have_frontier_delta(values: Iterable[str] | None) -> bool:
    return bool(
        {
            str(item or "").strip()
            for item in (values or [])
            if str(item or "").strip()
        }
        & FRONTIER_REPLAN_ACK_DELTA_KINDS
    )


def repair_delta_kinds_have_accountable_progress(
    values: Iterable[str] | None,
) -> bool:
    return bool(
        {
            str(item or "").strip()
            for item in (values or [])
            if str(item or "").strip()
        }
        & ACCOUNTABLE_REPLAN_DELTA_KINDS
    )


def validate_repair_delta_claims(
    values: Iterable[str],
    *,
    agent_todo_summary: dict[str, Any] | None,
    agent_id: str | None,
    advancement_policy: str,
    next_action_changed: bool,
    vision_patch_written: bool,
    observed_at: datetime | None = None,
    selected_todo_id: str | None = None,
    newest_first_runs: list[dict[str, Any]] | None = None,
) -> tuple[list[str], list[dict[str, Any]], list[dict[str, str]]]:
    """Validate requested repair-delta claims against authoritative TypeScript rules."""

    result = effect_runtime_projection_result(
        "work_item.repair_delta.evaluate",
        {
            "operation": "validate",
            "values": [str(item) if item is not None else "" for item in values],
            "agent_todo_summary": _json_safe(agent_todo_summary),
            "agent_id": agent_id,
            "advancement_policy": advancement_policy,
            "next_action_changed": bool(next_action_changed),
            "vision_patch_written": bool(vision_patch_written),
            "observed_at": observed_at.isoformat() if observed_at is not None else None,
            "selected_todo_id": selected_todo_id,
            "newest_first_runs": _project_newest_first_runs(newest_first_runs),
        },
    )
    accepted = list(cast(list[str], result.get("accepted") or []))
    evidence = list(cast(list[dict[str, Any]], result.get("evidence") or []))
    rejected = list(cast(list[dict[str, str]], result.get("rejected") or []))
    return accepted, evidence, rejected


def build_repair_delta_contract(
    *,
    requested_delta_kinds: list[str],
    active_state_next_action_update: dict[str, Any] | None,
    agent_vision: dict[str, Any] | None,
    existing_agent_vision: dict[str, Any] | None,
    agent_todo_summary: dict[str, Any] | None,
    agent_id: str | None,
    dry_run: bool,
    selected_todo_id: str | None = None,
    newest_first_runs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build the machine-validated replan delta at the work-item boundary."""

    return dict(
        effect_runtime_projection_result(
            "work_item.repair_delta.evaluate",
            {
                "operation": "build",
                "requested_delta_kinds": list(requested_delta_kinds),
                "active_state_next_action_update": _json_safe(active_state_next_action_update),
                "agent_vision": _json_safe(agent_vision),
                "existing_agent_vision": _json_safe(existing_agent_vision),
                "agent_todo_summary": _json_safe(agent_todo_summary),
                "agent_id": agent_id,
                "dry_run": bool(dry_run),
                "selected_todo_id": selected_todo_id,
                "newest_first_runs": _project_newest_first_runs(newest_first_runs),
            },
        )
    )
