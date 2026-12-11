"""Python adapter for TS-owned autonomous replan ACK normalization and frontier lookup."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import NamedTuple, cast

from ..effect_runtime import (
    effect_runtime_result as _ts_ack_runtime,
    effect_runtime_result as effect_runtime_result,
)
from ..goals.goal_vision_policy import DEFAULT_EFFECTIVE_TURN_REPLAN_THRESHOLD
from .autonomous_replan_ack_history import (
    AckMapping,
    AckObject,
    _admission_event_index as _admission_event_index,
    _attach_writeback_order_owned,
    _binding_text as _binding_text,
    _event_details as _event_details,
    _expected_todo_receipt as _expected_todo_receipt,
    _original_writeback_event_index as _original_writeback_event_index,
    _owned_records as _owned_records,
    _owner_goal_ref as _owner_goal_ref,
    _parsed_exact_goal_ref as _parsed_exact_goal_ref,
    _record_owned_by_goal_ref as _record_owned_by_goal_ref,
    _source_run as _source_run,
    _writeback_event_is_bound as _writeback_event_is_bound,
    attach_historical_ack_writeback_order as attach_historical_ack_writeback_order,
    drop_unowned_recorded_replan_acks as drop_unowned_recorded_replan_acks,
)

AUTONOMOUS_REPLAN_ACK_MATERIAL_RUN_WINDOW = DEFAULT_EFFECTIVE_TURN_REPLAN_THRESHOLD
AUTONOMOUS_REPLAN_ACK_RECOVERY_CANDIDATE_LIMIT = 8
AUTONOMOUS_REPLAN_PERIODIC_LOOKBACK = AUTONOMOUS_REPLAN_ACK_MATERIAL_RUN_WINDOW * 3

_ACK_POLICY_HANDLER = "work_item.autonomous_replan_ack.evaluate"


class SettlementHistoryQualification(NamedTuple):
    accepted_blocked_replans: frozenset[int]
    active_turn_retries: frozenset[int]


def _to_plain_json(value: object) -> object:
    if isinstance(value, Mapping):
        return {str(k): _to_plain_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_plain_json(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _evaluate_ts_ack(request: AckObject) -> AckObject:
    result = _ts_ack_runtime(_ACK_POLICY_HANDLER, request)
    if not isinstance(result, Mapping):
        raise RuntimeError("TypeScript autonomous_replan_ack result must be an object")
    return dict(result)


def _accepted_semantic_delta(ack: object) -> AckMapping | None:
    if not isinstance(ack, Mapping) or ack.get("recorded") is not True:
        return None
    semantic_delta = ack.get("semantic_delta")
    if not isinstance(semantic_delta, Mapping) or semantic_delta.get("accepted") is not True:
        return None
    return semantic_delta


def qualify_settlement_history(
    runs: Sequence[AckMapping], *, observed_at: str | None = None,
) -> SettlementHistoryQualification:
    """Transport a history batch to its settlement owner, preserving originals."""

    candidates = [
        index
        for index, run in enumerate(runs)
        if run.get("replan_obligation_id")
        or (observed_at is not None and "blocked_retry" in run)
    ]
    if not candidates:
        return SettlementHistoryQualification(frozenset(), frozenset())
    fields = (
        "goal_id", "agent_id", "todo_id", "turn_instance_id", "replan_obligation_id",
        "settlement_identity", "delivery_outcome", "progress_observation",
        "autonomous_replan_ack", "vision_checkpoint", "blocked_retry",
    )
    result = effect_runtime_result("quota.settlement.read", {
        "schema_version": "loopx_quota_history_qualification_request_v0",
        "observed_at": observed_at,
        "runs": [{key: runs[index][key] for key in fields if key in runs[index]}
                 for index in candidates],
    }, large_local_snapshot=True)
    result_map: AckMapping = result if isinstance(result, Mapping) else {}

    def indexes(field: str) -> frozenset[int]:
        values = result_map.get(field)
        if not isinstance(values, list):
            raise RuntimeError("TypeScript settlement history result must contain valid indexes")
        resolved: list[int] = []
        for index in values:
            if not isinstance(index, int) or type(index) is not int or not 0 <= index < len(candidates):
                raise RuntimeError("TypeScript settlement history result must contain valid indexes")
            resolved.append(candidates[index])
        return frozenset(resolved)

    return SettlementHistoryQualification(indexes("accepted_indexes"), indexes("active_retry_indexes"))


def accepted_blocked_replan_history_indexes(runs: Sequence[AckMapping]) -> frozenset[int]:
    """Legacy outcome reader needs administrative qualification, not a clock."""
    return qualify_settlement_history(runs).accepted_blocked_replans


def ack_binds_trigger_checkpoints(ack: AckMapping | None) -> bool:
    """Return whether an ACK binds exact typed trigger revisions."""
    result = _evaluate_ts_ack(
        {"operation": "ack_binds_trigger_checkpoints", "ack": _to_plain_json(ack)}
    )
    return bool(result.get("binds"))


def normalize_projected_autonomous_replan_ack(
    ack: AckMapping | None,
) -> AckObject | None:
    """Return only ACKs already carrying the current semantic contract."""
    if _accepted_semantic_delta(ack) is None or not isinstance(ack, Mapping):
        return None
    return dict(ack)


def autonomous_replan_ack_recorded(run: AckMapping) -> bool:
    return _accepted_semantic_delta(run.get("autonomous_replan_ack")) is not None


def watch_lane_continuation_todo_ids(
    delta_contract: AckMapping | None,
) -> list[str]:
    """Return the exact Todo evidence carried by a validated watch delta."""
    result = _evaluate_ts_ack(
        {
            "operation": "watch_lane_continuation_todo_ids",
            "delta_contract": _to_plain_json(delta_contract),
        }
    )
    raw = result.get("todo_ids")
    return [str(item) for item in cast(list[object], raw)] if isinstance(raw, list) else []


def compact_autonomous_replan_ack(run: AckMapping | None) -> AckObject | None:
    result = _evaluate_ts_ack({"operation": "compact_ack", "run": _to_plain_json(run)})
    ack = result.get("ack")
    return dict(ack) if isinstance(ack, Mapping) else None


def autonomous_replan_ack_candidates_for_obligation(
    newest_first_runs: Sequence[AckMapping] | None,
    *,
    goal_id: str | None,
    agent_id: str | None,
    obligation_id: str | None,
    limit: int = AUTONOMOUS_REPLAN_ACK_RECOVERY_CANDIDATE_LIMIT,
) -> list[AckObject]:
    """Project a bounded set of exact durable ACK candidates for recovery."""
    result = _evaluate_ts_ack(
        {
            "operation": "candidates_for_obligation",
            "newest_first_runs": [_to_plain_json(run) for run in (newest_first_runs or ())],
            "goal_id": goal_id,
            "agent_id": agent_id,
            "obligation_id": obligation_id,
            "limit": limit,
        }
    )
    raw = result.get("candidates")
    return (
        [dict(item) for item in cast(list[object], raw) if isinstance(item, Mapping)]
        if isinstance(raw, list)
        else []
    )


def historical_ack_candidates_with_writeback_order(
    newest_first_runs: Sequence[AckMapping] | None, *,
    goal_id: str, agent_id: str, obligation_id: str | None,
    guard_scoped: bool = True, runtime_root: Path | str | None = None,
    source_route: object = None,
    guard_recorded_at: str | None = None, guard_turn_instance_id: str | None = None,
    goal_ref: AckMapping | None = None,
    admission_event_id: str | None = None,
) -> list[AckObject]:
    """Project obligation candidates and attach their original writeback order."""
    from ...rollout_event_log import load_rollout_events, rollout_event_log_path

    owner = _owner_goal_ref(goal_ref, goal_id=goal_id)
    owned_runs = _owned_records(newest_first_runs, owner)
    selected = _binding_text(obligation_id) if guard_scoped else ""
    candidates = autonomous_replan_ack_candidates_for_obligation(
        owned_runs, goal_id=goal_id, agent_id=agent_id, obligation_id=selected or None)
    route: AckMapping = source_route if isinstance(source_route, Mapping) else {}
    root_text = runtime_root or route.get("runtime_root")
    root = Path(str(root_text)) if root_text else None
    if root is None or not selected:
        return candidates
    _attach_writeback_order_owned(
        candidates, load_rollout_events(rollout_event_log_path(root, goal_id)),
        goal_id=goal_id, agent_id=agent_id, obligation_id=selected,
        guard_recorded_at=guard_recorded_at, guard_turn_instance_id=guard_turn_instance_id,
        owned_runs=owned_runs, owner=owner, admission_event_id=admission_event_id,
    )
    return candidates


def load_receipt_replan_ack_candidates(
    runtime_root: Path, *, goal_id: str, agent_id: str, obligation_id: str,
    guard_recorded_at: str | None = None, guard_turn_instance_id: str | None = None,
    goal_ref: AckMapping | None = None,
    admission_event_id: str | None = None,
) -> list[AckObject]:
    """Read exact recovery candidates without widening ordinary status history."""
    from ...history import load_index_snapshot
    from ..runtime.time import chronology_key

    runs = load_index_snapshot(
        runtime_root / "goals" / goal_id / "runs" / "index.jsonl",
        include_artifact_status=False,
    ).records
    newest_first = [run for _, run in sorted(enumerate(runs),
        key=lambda item: (*chronology_key(item[1].get("generated_at")), item[0]), reverse=True)]
    return historical_ack_candidates_with_writeback_order(
        newest_first, goal_id=goal_id, agent_id=agent_id, obligation_id=obligation_id,
        runtime_root=runtime_root, guard_recorded_at=guard_recorded_at,
        guard_turn_instance_id=guard_turn_instance_id, goal_ref=goal_ref,
        admission_event_id=admission_event_id,
    )


def latest_blocked_successor_frontier_identity(
    latest_runs: Sequence[AckMapping] | None,
    *,
    agent_id: str | None = None,
) -> str | None:
    result = _evaluate_ts_ack(
        {
            "operation": "latest_monitor_frontier_identity",
            "latest_runs": [_to_plain_json(run) for run in (latest_runs or ())],
            "agent_id": agent_id,
            "include_generic_watch": False,
            "watch_todo_ids": [],
        }
    )
    value = result.get("frontier_identity")
    return str(value) if isinstance(value, str) and value else None


def latest_monitor_replan_frontier_identity(
    latest_runs: Sequence[AckMapping] | None,
    *,
    agent_id: str | None = None,
    watch_todo_ids: Sequence[str] | None = None,
) -> str | None:
    """Return the latest monitor identity that a durable replan ACK must bind."""
    result = _evaluate_ts_ack(
        {
            "operation": "latest_monitor_frontier_identity",
            "latest_runs": [_to_plain_json(run) for run in (latest_runs or ())],
            "agent_id": agent_id,
            "include_generic_watch": True,
            "watch_todo_ids": list(watch_todo_ids or ()),
        }
    )
    value = result.get("frontier_identity")
    return str(value) if isinstance(value, str) and value else None


def autonomous_replan_ack_matches_frontier(
    ack: AckMapping | None,
    obligation: AckMapping | None,
) -> bool:
    result = _evaluate_ts_ack(
        {
            "operation": "matches_frontier",
            "ack": _to_plain_json(ack),
            "obligation": _to_plain_json(obligation),
        }
    )
    return bool(result.get("matches"))


def autonomous_replan_ack_matches_agent(
    ack: AckMapping | None,
    *,
    agent_id: str | None,
) -> bool:
    result = _evaluate_ts_ack(
        {
            "operation": "matches_agent",
            "ack": _to_plain_json(ack),
            "agent_id": agent_id,
        }
    )
    return bool(result.get("matches"))


def latest_autonomous_replan_ack_for_projection(
    latest_runs: Sequence[AckMapping] | None,
    *,
    neutral_classifications: set[str],
) -> AckObject | None:
    """Return the newest durable replan ACK this lane may still use."""
    result = _evaluate_ts_ack(
        {
            "operation": "latest_for_projection",
            "latest_runs": [_to_plain_json(run) for run in (latest_runs or ())],
            "neutral_classifications": sorted(neutral_classifications),
        }
    )
    ack = result.get("ack")
    return dict(ack) if isinstance(ack, Mapping) else None
