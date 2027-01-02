"""Autonomous replan obligation composition and run-history entrypoints."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence, Set as AbstractSet
from typing import cast

from ..effect_runtime import effect_runtime_projection_result
from .autonomous_replan_policy import (
    AUTONOMOUS_REPLAN_DEFAULT_STOP_CONDITION as AUTONOMOUS_REPLAN_DEFAULT_STOP_CONDITION,
    AUTONOMOUS_REPLAN_DEFAULT_STOP_CONTRACT_ID as AUTONOMOUS_REPLAN_DEFAULT_STOP_CONTRACT_ID,
    AUTONOMOUS_REPLAN_DIGEST_COMPATIBILITY_STOP_CONDITION as AUTONOMOUS_REPLAN_DIGEST_COMPATIBILITY_STOP_CONDITION,
    AUTONOMOUS_REPLAN_STALL_THRESHOLD as AUTONOMOUS_REPLAN_STALL_THRESHOLD,
    MAX_AUTONOMOUS_REPLAN_TRIGGERS as MAX_AUTONOMOUS_REPLAN_TRIGGERS,
    MONITOR_NO_CHANGE_STREAK_THRESHOLD as MONITOR_NO_CHANGE_STREAK_THRESHOLD,
    REPLAN_NOVELTY_GUIDANCE as REPLAN_NOVELTY_GUIDANCE,
    REPLAN_NOVELTY_POLICY_SCHEMA_VERSION as REPLAN_NOVELTY_POLICY_SCHEMA_VERSION,
    TODO_LIFECYCLE_SETTLEMENT_RESOLUTION_MODE as TODO_LIFECYCLE_SETTLEMENT_RESOLUTION_MODE,
    Payload as Payload,
    PayloadView as PayloadView,
    PublicSafeText as PublicSafeText,
    build_autonomous_replan_cli_actions as build_autonomous_replan_cli_actions,
    build_replan_novelty_policy as build_replan_novelty_policy,
    ensure_replan_novelty_policy as ensure_replan_novelty_policy,
    project_todo_lifecycle_settlement_reentry as project_todo_lifecycle_settlement_reentry,
    replan_obligation_id_from_packet as replan_obligation_id_from_packet,
    todo_lifecycle_settlement_obligation as todo_lifecycle_settlement_obligation,
    with_replan_novelty_guidance as with_replan_novelty_guidance,
)
from .external_progress_review import external_progress_review_obligation
from .replan_history_codec import project_replan_history

AckRecorded = Callable[[dict[str, object]], bool]

_OBLIGATION_POLICY_METHOD = "work_item.autonomous_replan_obligation.evaluate"
_OBLIGATION_REQUEST_SCHEMA = "work_item_autonomous_replan_obligation_request_v0"


def _to_plain_json(value: object) -> object:
    if isinstance(value, Mapping):
        return {str(k): _to_plain_json(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_to_plain_json(item) for item in value]
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _single_public_agent_id(items: Sequence[PayloadView]) -> str | None:
    agent_ids = {
        text
        for item in items
        if isinstance(item, Mapping) and (text := str(item.get("agent_id") or "").strip())
    }
    return next(iter(agent_ids)) if len(agent_ids) == 1 else None


def run_history_agent_id(run: PayloadView) -> str | None:
    agent_id = str(run.get("agent_id") or "").strip()
    if agent_id:
        return agent_id
    monitor_target = run_history_monitor_target(run)
    if isinstance(monitor_target, Mapping):
        return str(monitor_target.get("agent_id") or "").strip() or None
    return None


def _external_review_agent_runs(
    latest_runs: Sequence[PayloadView] | None,
    *,
    neutral_classifications: AbstractSet[str],
    agent_id: str | None,
) -> list[Payload]:
    """Scope receipt joins to the same newest attributable lane as history."""

    runs = list(latest_runs or ())
    if not runs:
        return []
    rows = [
        {
            "index": idx,
            "classification": str(run.get("classification") or ""),
            "owner": run_history_agent_id(run),
        }
        for idx, run in enumerate(runs)
        if isinstance(run, Mapping)
    ]
    if not rows:
        return []
    response = effect_runtime_projection_result(
        _OBLIGATION_POLICY_METHOD,
        {
            "schema_version": _OBLIGATION_REQUEST_SCHEMA,
            "operation": "select_external_review_indices",
            "rows": rows,
            "neutral_classifications": sorted(neutral_classifications),
            "agent_id": agent_id,
        },
    )
    raw_indices = response.get("indices")
    if not isinstance(raw_indices, list):
        raise RuntimeError(
            "work_item.autonomous_replan_obligation.evaluate(select_external_review_indices) "
            "returned non-list indices"
        )
    selected: list[Payload] = []
    for raw_idx in raw_indices:
        if isinstance(raw_idx, int) and not isinstance(raw_idx, bool) and 0 <= raw_idx < len(runs):
            run = runs[raw_idx]
            selected.append(cast(Payload, run) if isinstance(run, dict) else dict(run))
    return selected


def run_history_monitor_target(run: PayloadView) -> Payload | None:
    target = run.get("monitor_target")
    if isinstance(target, Mapping):
        return cast(Payload, target) if isinstance(target, dict) else dict(target)
    event = run.get("monitor_event")
    if isinstance(event, Mapping):
        nested = event.get("monitor_target")
        if isinstance(nested, Mapping):
            return cast(Payload, nested) if isinstance(nested, dict) else dict(nested)
    return None


def run_history_monitor_wait_already_acknowledged(
    latest_runs: Sequence[PayloadView] | None,
    *,
    signal_count: int,
    autonomous_replan_ack_recorded: AckRecorded,
    neutral_classifications: AbstractSet[str],
) -> bool:
    """Return true when newer monitor-poll stalls already have a compact ack run behind them."""

    runs = list(latest_runs or ())
    tail = runs[signal_count:]
    if not tail:
        return False
    rows: list[dict[str, object]] = []
    for run in tail:
        if not isinstance(run, Mapping):
            continue
        run_dict = cast(Payload, run) if isinstance(run, dict) else dict(run)
        rows.append(
            {
                "ack_recorded": bool(autonomous_replan_ack_recorded(run_dict)),
                "classification": str(run.get("classification") or ""),
            }
        )
    if not rows:
        return False
    response = effect_runtime_projection_result(
        _OBLIGATION_POLICY_METHOD,
        {
            "schema_version": _OBLIGATION_REQUEST_SCHEMA,
            "operation": "monitor_wait_acknowledged",
            "rows": rows,
            "neutral_classifications": sorted(neutral_classifications),
        },
    )
    acknowledged = response.get("acknowledged")
    if not isinstance(acknowledged, bool):
        raise RuntimeError(
            "work_item.autonomous_replan_obligation.evaluate(monitor_wait_acknowledged) "
            "returned non-boolean acknowledged"
        )
    return acknowledged


def autonomous_replan_periodic_review_from_runs(
    latest_runs: Sequence[PayloadView] | None,
    *,
    agent_todos: PayloadView | None,
    autonomous_replan_ack_recorded: AckRecorded,
    neutral_classifications: AbstractSet[str],
    periodic_run_threshold: int,
    build_autonomous_replan_obligation: Callable[..., Payload | None],
) -> Payload | None:
    neutral_set = (
        neutral_classifications
        if isinstance(neutral_classifications, set)
        else set(neutral_classifications)
    )
    trigger = project_replan_history(
        latest_runs or (),
        operation="periodic",
        ack_recorded=autonomous_replan_ack_recorded,
        neutral_classifications=neutral_set,
        periodic_threshold=periodic_run_threshold,
    )
    return (
        build_autonomous_replan_obligation([trigger], agent_todos=agent_todos)
        if trigger
        else None
    )


def build_autonomous_replan_obligation(
    evidence: Sequence[PayloadView],
    *,
    agent_todos: PayloadView | None,
    public_safe_compact_text: PublicSafeText,
    autonomous_replan_schema_version: str,
    autonomous_replan_stall_threshold: int,
    dead_monitor_repeat_threshold: int,
    dead_monitor_repeat_schema_version: str,
) -> Payload | None:
    resolved_evidence: Sequence[PayloadView] = evidence
    if not resolved_evidence:
        monitor_evidence = project_replan_history(
            operation="monitor_streak",
            agent_todos=agent_todos,
            streak_threshold=MONITOR_NO_CHANGE_STREAK_THRESHOLD,
            monitor_schema=dead_monitor_repeat_schema_version,
        )
        if monitor_evidence:
            resolved_evidence = [monitor_evidence]
    if not resolved_evidence:
        return None

    first_open: PayloadView = {}
    if isinstance(agent_todos, Mapping):
        open_items = agent_todos.get("first_open_items")
        if isinstance(open_items, list) and open_items and isinstance(open_items[0], Mapping):
            first_open = open_items[0]

    first_open_text = public_safe_compact_text(first_open.get("text"), limit=140)
    raw_priority = first_open.get("priority")
    raw_claimed_by = first_open.get("claimed_by")
    response = effect_runtime_projection_result(
        _OBLIGATION_POLICY_METHOD,
        {
            "schema_version": _OBLIGATION_REQUEST_SCHEMA,
            "operation": "build_obligation",
            "evidence": [_to_plain_json(item) for item in resolved_evidence],
            "first_open_text": first_open_text,
            "first_open_priority": _to_plain_json(raw_priority) if raw_priority else None,
            "first_open_claimed_by": (
                str(raw_claimed_by) if raw_claimed_by else None
            ),
            "autonomous_replan_schema_version": autonomous_replan_schema_version,
            "autonomous_replan_stall_threshold": autonomous_replan_stall_threshold,
            "dead_monitor_repeat_threshold": dead_monitor_repeat_threshold,
            "dead_monitor_repeat_schema_version": dead_monitor_repeat_schema_version,
            "stop_condition": AUTONOMOUS_REPLAN_DEFAULT_STOP_CONDITION,
        },
    )
    obligation = response.get("obligation")
    if not isinstance(obligation, dict):
        raise RuntimeError(
            "work_item.autonomous_replan_obligation.evaluate(build_obligation) "
            "returned non-object obligation"
        )
    return cast(Payload, obligation)


def build_autonomous_replan_obligation_payload(
    *,
    schema_version: str,
    stall_threshold: int,
    trigger_count: int,
    triggers: Sequence[PayloadView],
    guidance_actions: Sequence[str],
    todo_actions: Sequence[PayloadView],
    stop_condition: str,
    recommended_action: str,
    agent_id: str | None = None,
    include_agent_id: bool = False,
    rearmed_after_obligation_id: str | None = None,
    extra_fields: PayloadView | None = None,
) -> Payload:
    response = effect_runtime_projection_result(
        _OBLIGATION_POLICY_METHOD,
        {
            "schema_version": _OBLIGATION_REQUEST_SCHEMA,
            "operation": "build_payload",
            "schema_version_value": schema_version,
            "stall_threshold": stall_threshold,
            "trigger_count": trigger_count,
            "triggers": [_to_plain_json(item) for item in triggers],
            "guidance_actions": list(guidance_actions),
            "todo_actions": [_to_plain_json(item) for item in todo_actions],
            "stop_condition": stop_condition,
            "recommended_action": recommended_action,
            "agent_id": agent_id,
            "include_agent_id": include_agent_id,
            "rearmed_after_obligation_id": rearmed_after_obligation_id,
            "extra_fields": (
                _to_plain_json(extra_fields) if extra_fields is not None else None
            ),
        },
    )
    obligation = response.get("obligation")
    if not isinstance(obligation, dict):
        raise RuntimeError(
            "work_item.autonomous_replan_obligation.evaluate(build_payload) "
            "returned non-object obligation"
        )
    return cast(Payload, obligation)


def autonomous_replan_obligation_from_runs(
    latest_runs: Sequence[PayloadView] | None,
    *,
    agent_todos: PayloadView | None,
    agent_id: str | None = None,
    autonomous_replan_ack_recorded: AckRecorded,
    neutral_classifications: AbstractSet[str],
    build_autonomous_replan_obligation: Callable[..., Payload | None],
    autonomous_replan_stall_threshold: int,
    dead_monitor_repeat_threshold: int,
    dead_monitor_repeat_schema_version: str,
    periodic_run_threshold: int,
    external_progress_review: PayloadView | None = None,
    effective_turn_cadence: PayloadView | None = None,
) -> Payload | None:
    neutral_set = (
        neutral_classifications
        if isinstance(neutral_classifications, set)
        else set(neutral_classifications)
    )
    cadence_arg = (
        None
        if effective_turn_cadence is None
        else (
            cast(Payload, effective_turn_cadence)
            if isinstance(effective_turn_cadence, dict)
            else dict(effective_turn_cadence)
        )
    )
    trigger = project_replan_history(
        latest_runs or (),
        agent_todos=agent_todos,
        agent_id=agent_id,
        ack_recorded=autonomous_replan_ack_recorded,
        neutral_classifications=neutral_set,
        stall_threshold=autonomous_replan_stall_threshold,
        monitor_threshold=dead_monitor_repeat_threshold,
        monitor_schema=dead_monitor_repeat_schema_version,
        periodic_threshold=periodic_run_threshold,
        effective_turn_cadence=cadence_arg,
    )
    if trigger and trigger.get("kind") == "typed_progress_repeat":
        return build_autonomous_replan_obligation([trigger], agent_todos=agent_todos)

    # The TypeScript history owner keeps the established trigger rules. The
    # optional receipt source only takes precedence over monitor/periodic review
    # when a pinned assist policy has formed its own obligation.
    if external_progress_review is not None:
        todos_dict = (
            None
            if agent_todos is None
            else (cast(Payload, agent_todos) if isinstance(agent_todos, dict) else dict(agent_todos))
        )
        review_obligation = external_progress_review_obligation(
            _external_review_agent_runs(
                latest_runs,
                neutral_classifications=neutral_set,
                agent_id=agent_id,
            ),
            external_progress_review=external_progress_review,
            agent_id=agent_id,
            ack_recorded=autonomous_replan_ack_recorded,
            build_obligation=build_autonomous_replan_obligation,
            agent_todos=todos_dict,
            neutral_classifications=neutral_set,
        )
        if review_obligation:
            return review_obligation

    return (
        build_autonomous_replan_obligation([trigger], agent_todos=agent_todos)
        if trigger
        else None
    )
