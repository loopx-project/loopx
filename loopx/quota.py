from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict, TypeVar, cast

if TYPE_CHECKING:
    from .control_plane.effect_program import SettlementIdentity, SettlementResult
    from .control_plane.goals.goal_frontier.fallback_source import FallbackTodoSource

from .control_plane import compact_control_plane_policy
from .control_plane.effect_program import (
    ReceiptBoundMonitorPhase, ReceiptBoundReplayPhase, ReceiptBoundTerminalPhase,
)
from .control_plane.goals.activation import goal_is_stopped
from .control_plane.quota.blocked_retry import overlay_active_turn_retries
from .control_plane.quota.decision_summary import goal_status_health_ok as _goal_status_health_ok
from .control_plane.quota.goal_boundary import registry_goal_by_id as _registry_goal_by_id
from .control_plane.quota.heartbeat_recommendation import (
    HEARTBEAT_HANDOFF_READINESS_COMPACT_FIELDS as HANDOFF_READINESS_COMPACT_FIELDS,
    HEARTBEAT_POST_HANDOFF_RUN_COMPACT_FIELDS as POST_HANDOFF_RUN_COMPACT_FIELDS,
)
from .control_plane.quota.ledger_readback import (
    _resolve_runs_dir,
    QUOTA_EVENT_UNREADABLE_EVENT_INVALID,
    QUOTA_EVENT_UNREADABLE_REASONS,
    QUOTA_SLOT_SPENT_CLASSIFICATION,
    QUOTA_SLOT_VOIDED_CLASSIFICATION,
    net_quota_slot_spend,
    quota_slot_contribution,  # noqa: F401
    quota_slot_observation, note_unparseable_quota_stamp as _note_unparseable_quota_stamp,
)
from .control_plane.quota.monitor_poll import (
    build_quota_monitor_poll_event as build_quota_monitor_poll_event,
    record_quota_monitor_poll_for_decision,
    resolve_monitor_poll_target,
)
from .control_plane.quota.policy_constants import (
    AUTONOMOUS_CANDIDATE_CONTEXT_FIELDS,  # noqa: F401
    DEFAULT_COMPUTE_QUOTA,
    DEFAULT_SLOT_MINUTES,
    DEFAULT_WINDOW_HOURS,
    FOCUS_WAIT_LIFECYCLE_MARKERS,
    FOCUS_WAIT_REASON,
    MONITOR_DUE_ITEM_LIMIT,  # noqa: F401
    SELF_REPAIR_SPEND_ACTIONS,
)
from .control_plane.quota.recent_runs import goal_latest_run as _goal_latest_run
from .control_plane.quota.scheduler_ack import (
    QUOTA_SCHEDULER_ACK_CLASSIFICATION,
    record_quota_scheduler_ack_for_decision,
)
from .control_plane.quota.settlement import (
    attach_auxiliary_monitor_settlement_resume,
    read_quota_spend_precheck,
    settlement_result_payload,
)
from .control_plane.quota.spend_sources import (
    DEFAULT_SLOT_SPEND_SOURCE,
    TURN_SCOPED_SLOT_SPEND_SOURCES,
    VISIBLE_GOAL_SLOT_SPEND_SOURCE,
)
from .control_plane.quota.states import AutomaticTurnPauseCause, QUOTA_STATE_ORDER
from .control_plane.runtime.time import now_utc_iso, parse_timestamp as _parse_timestamp
from .control_plane.scheduler.execution_context import SchedulerExecutionContextResolution
from .control_plane.scheduler.state import CODEX_APP_SURFACE
from .control_plane.status.diagnose_projection import _synthetic_contract_mask
from .control_plane.todos.contract import normalize_todo_claimed_by, normalize_todo_id
from .control_plane.todos.todo_semantics import (
    todo_projection_sort_key as _todo_projection_sort_key,  # noqa: F401
)
from .execution_profile import execution_profile_outcome_floor, outcome_floor_threshold
from .presentation.renderers.quota_event_markdown import (
    render_quota_slot_preview_markdown as render_quota_slot_preview_markdown,
)
from .presentation.renderers.quota_markdown import (
    render_quota_markdown as render_quota_markdown,
    render_quota_scheduler_ack_markdown as render_quota_scheduler_ack_markdown,
    render_quota_should_run_markdown as render_quota_should_run_markdown,
)

_PUBLIC_COMPAT_REEXPORTS = {
    "AUTONOMOUS_CANDIDATE_CONTEXT_FIELDS": "loopx.control_plane.quota.policy_constants",
    "MONITOR_DUE_ITEM_LIMIT": "loopx.control_plane.quota.policy_constants",
    "build_quota_monitor_poll_event": "loopx.control_plane.quota.monitor_poll",
    "render_quota_markdown": "loopx.presentation.renderers.quota_markdown",
    "render_quota_scheduler_ack_markdown": "loopx.presentation.renderers.quota_markdown",
    "render_quota_should_run_markdown": "loopx.presentation.renderers.quota_markdown",
    "quota_slot_contribution": "loopx.control_plane.quota.ledger_readback",
    "build_quota_slot_void_event": "loopx.control_plane.quota.slot_accounting",
    "record_quota_slot_void_from_preview": "loopx.control_plane.quota.slot_accounting",
    "render_quota_slot_preview_markdown": "loopx.presentation.renderers.quota_event_markdown",
}
_LAZY_PUBLIC_COMPAT_REEXPORTS = frozenset({
    "build_quota_slot_void_event",
    "record_quota_slot_void_from_preview",
})


def __getattr__(name: str) -> object:
    # Only legacy exports from execution adapters are lazy. Return their real
    # objects, not wrappers or a second implementation of quota transactions.
    if name not in _LAZY_PUBLIC_COMPAT_REEXPORTS:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    from importlib import import_module

    value: object = getattr(import_module(_PUBLIC_COMPAT_REEXPORTS[name]), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_PUBLIC_COMPAT_REEXPORTS))


AUTONOMOUS_REPLAN_ACK_NEUTRAL_CLASSIFICATIONS = {
    QUOTA_SLOT_SPENT_CLASSIFICATION,
    QUOTA_SLOT_VOIDED_CLASSIFICATION,
    QUOTA_SCHEDULER_ACK_CLASSIFICATION,
    "delivery_completion_spend_accounted_v0",
}

_PLAN_ATTENTION_OPTIONAL_FIELDS = (
    "operator_question", "agent_command", "controller_stage", "missing_gates",
    "next_handoff_condition", "handoff_readiness", "handoff_mode",
    "user_todos", "agent_todos", "active_state_next_action",
    "active_state_next_action_entries", "recommendation_context",
    "standing_decision_authority", "long_task_cadence_hint",
    "stale_latest_run_warning", "backlog_hygiene_warning",
    "completed_todo_archive_warning", "dreaming_proposal", "dreaming_lane_badge",
)
_HANDOFF_OUTCOME_FLOOR_BYPASS_STATES = frozenset(
    {"blocked_health", "operator_gate", "waiting", "paused", "throttled"}
)
_FOCUS_WAIT_OVERRIDE_BYPASS_STATES = frozenset(
    {"blocked_health", "operator_gate", "waiting", "paused"}
)
_FOCUS_WAIT_FIELDS: dict[str, object] = {
    "state": "focus_wait",
    "reason": FOCUS_WAIT_REASON,
    "blocked_action_scope": "delivery_focus",
    "focus_wait": True,
}
_T = TypeVar("_T")


class _QuotaPlanSummary(TypedDict):
    registered_goals: int
    health_blockers: int
    next_automatic_turn: object
    states: dict[str, int]


def _as_dict(value: object) -> dict[str, object]:
    return cast("dict[str, object]", value) if isinstance(value, dict) else {}


def _as_dict_or_none(value: object) -> dict[str, object] | None:
    return cast("dict[str, object]", value) if isinstance(value, dict) else None


def _as_list(value: object) -> list[object]:
    return cast("list[object]", value) if isinstance(value, list) else []


def _dict_items(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    return [cast("dict[str, object]", item) for item in value if isinstance(item, dict)]


def _string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [text for item in value if (text := str(item).strip())]


def _unreadable_ledger_reason(count: int) -> str:
    return (
        f"{count} quota ledger event(s) could not "
        "be read back; the remaining quota is unknown and cannot be spent"
    )


def _validate_goal_id_path_segment(goal_id: str) -> str:
    value = goal_id.strip()
    if not value:
        raise ValueError("goal id is required")
    if value in {".", ".."} or "/" in value or "\\" in value:
        raise ValueError("goal id must be a single path segment")
    if Path(value).name != value:
        raise ValueError("goal id must not include path traversal")
    return value


def _resolve_reward_memory_experiment_from_status(
    status_payload: Mapping[str, object], *, goal_id: str, agent_id: str | None,
) -> dict[str, object] | None:
    from .capabilities.reward_memory.experiment import (
        resolve_reward_memory_experiment_from_status as _impl,
    )
    return _impl(status_payload, goal_id=goal_id, agent_id=agent_id)


def _number(value: object, *, default: float) -> float:
    if isinstance(value, bool):
        return default
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.strip())
        except ValueError:
            return default
    return default


def _int_number(value: object, *, default: int) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        try:
            return int(value)
        except (ValueError, OverflowError):
            return default
    if isinstance(value, str):
        try:
            return int(float(value.strip()))
        except (ValueError, OverflowError):
            return default
    return default


def _clamp_compute(value: float) -> float:
    return round(min(1.0, max(0.0, value)), 2)


def _text_values(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple, set)):
        values: list[str] = []
        for item in value:
            values.extend(_text_values(item))
        return values
    return [str(value)]


def _has_focus_wait_marker(*values: object) -> bool:
    return any(
        text.strip().lower() in FOCUS_WAIT_LIFECYCLE_MARKERS
        for value in values
        for text in _text_values(value)
    )


def quota_with_handoff_outcome_floor(
    quota: dict[str, object],
    *,
    waiting_on: str | None = None,
    project_asset: Mapping[str, object] | None = None,
    handoff_readiness: Mapping[str, object] | None = None,
) -> dict[str, object]:
    if waiting_on != "codex" or not isinstance(handoff_readiness, Mapping) or not handoff_readiness:
        return quota
    profile = _as_dict_or_none(project_asset.get("execution_profile")) if isinstance(project_asset, Mapping) else None
    outcome_gap_streak = handoff_readiness.get("post_handoff_outcome_gap_streak")
    if not isinstance(outcome_gap_streak, int) or outcome_gap_streak <= 0:
        return quota
    threshold = outcome_floor_threshold(profile)
    if outcome_gap_streak < threshold:
        return quota
    from .control_plane.work_items.delivery_history import project_delivery_response

    latest = _as_dict_or_none(handoff_readiness.get("post_handoff_latest_run"))
    agent_todos = _as_dict_or_none(project_asset.get("agent_todos")) if isinstance(project_asset, Mapping) else None
    if latest is not None and not project_delivery_response(latest, agent_todos)["outcome_floor_applicable"]:
        return quota
    if str(quota.get("state") or "eligible") in _HANDOFF_OUTCOME_FLOOR_BYPASS_STATES:
        return quota

    floor = execution_profile_outcome_floor(profile)
    must_advance = _string_list(floor.get("must_advance"))
    avoid = _string_list(floor.get("avoid"))
    reason_parts = [
        f"handoff outcome floor not met: outcome_gap_streak={outcome_gap_streak}/{threshold}",
        "report blocker without spend or return with outcome-scale evidence",
    ]
    if must_advance:
        reason_parts.append(f"must_advance={'+'.join(must_advance)}")
    if avoid:
        reason_parts.append(f"avoid={'+'.join(avoid)}")

    blocked: dict[str, object] = {
        **quota, "state": "focus_wait", "reason": "; ".join(reason_parts),
        "blocked_action_scope": "delivery_outcome_floor", "focus_wait": True,
        "handoff_outcome_floor_block": True, "post_handoff_outcome_gap_streak": outcome_gap_streak,
        "outcome_gap_threshold": threshold,
    }
    if must_advance:
        blocked["must_advance"] = must_advance
        blocked["safe_bypass_allowed"] = True
        blocked["safe_bypass_kind"] = "outcome_floor_recovery"
        blocked["safe_bypass_policy"] = (
            "Outcome-floor recovery only: attempt one bounded "
            f"{'+'.join(must_advance)} evidence segment or write back a concrete blocker; "
            "avoid surface-only work; spend only after validated evidence/blocker writeback."
        )
    if avoid:
        blocked["avoid"] = avoid
    return blocked


def _quota_with_focus_wait_override(
    quota: dict[str, object],
    *,
    waiting_on: str | None = None,
    lifecycle_phase: object = None,
    lifecycle_flags: object = None,
    status: object = None,
) -> dict[str, object]:
    if waiting_on != "codex" or not _has_focus_wait_marker(lifecycle_phase, lifecycle_flags, status):
        return quota
    if str(quota.get("state") or "eligible") in _FOCUS_WAIT_OVERRIDE_BYPASS_STATES:
        return quota
    return {**quota, **_FOCUS_WAIT_FIELDS}


def goal_quota_config(goal: Mapping[str, object] | None) -> dict[str, object]:
    raw = _as_dict(goal.get("quota")) if goal else {}
    if goal and "compute_quota" in goal and "compute" not in raw:
        raw = {**raw, "compute": goal.get("compute_quota")}
    compute = _clamp_compute(_number(raw.get("compute"), default=DEFAULT_COMPUTE_QUOTA))
    window_hours = max(1, _int_number(raw.get("window_hours"), default=DEFAULT_WINDOW_HOURS))
    slot_minutes = max(1, _int_number(raw.get("slot_minutes"), default=DEFAULT_SLOT_MINUTES))
    spent_slots = max(0, _int_number(raw.get("spent_slots"), default=0))
    default_allowed_slots = round((window_hours * 60 / slot_minutes) * compute)
    allowed_slots = max(0, _int_number(raw.get("allowed_slots"), default=default_allowed_slots))
    payload: dict[str, object] = {
        "compute": compute, "window_hours": window_hours, "slot_minutes": slot_minutes,
        "allowed_slots": allowed_slots, "spent_slots": spent_slots,
    }
    if raw.get("next_eligible_at"):
        payload["next_eligible_at"] = str(raw.get("next_eligible_at"))
    # An unreadable quota event is a ledger integrity failure, not a spend of
    # zero: the projection that read it reports the count, and every consumer
    # of that projection has to fail closed instead of treating the spend as
    # absent.
    unreadable_event_count = _int_number(raw.get("unreadable_event_count"), default=0)
    if unreadable_event_count > 0:
        payload["unreadable_event_count"] = unreadable_event_count
        # The count says how many events broke; the reasons say why, so the
        # read-back can tell an operator which artifact to repair.
        reasons = raw.get("unreadable_event_reasons")
        if isinstance(reasons, list):
            validated = sorted({text for reason in reasons if (text := str(reason))})
            if validated:
                payload["unreadable_event_reasons"] = validated
    return payload


def goal_quota_with_spend_ledger(
    goal: Mapping[str, object] | None,
    runs: Sequence[Mapping[str, object]],
    *,
    now: datetime | None = None, runs_dir: Path | None = None,
) -> dict[str, object]:
    payload = goal_quota_config(goal)
    goal_id = str(goal.get("id") or "") if goal else ""
    goal_instance_id = str(goal.get("goal_instance_id") or "").strip() if goal is not None else ""
    current_time = now or datetime.now(timezone.utc).astimezone()
    if current_time.tzinfo is None:
        current_time = current_time.replace(tzinfo=timezone.utc)
    window_hours = _int_number(payload.get("window_hours"), default=DEFAULT_WINDOW_HOURS)
    try:
        # Ledger timestamps are UTC, so the cutoff is computed in UTC: doing the
        # subtraction in the host's offset can underflow (or not) at a different
        # instant and make the same ledger count differently per host timezone.
        window_start = current_time.astimezone(timezone.utc) - timedelta(hours=window_hours)
    except OverflowError:
        # A window longer than datetime can represent still covers every
        # representable event. It must not crash the Goal-wide history read.
        window_start = datetime.min.replace(tzinfo=timezone.utc)

    contributions: list[tuple[str, str, int]] = []
    spend_event_count = void_event_count = unreadable_event_count = 0
    unreadable_reasons: set[str] = set()
    resolved_runs_dir = _resolve_runs_dir(runs_dir) if runs_dir is not None else None

    for run in runs:
        if not isinstance(run, dict) or str(run.get("goal_id") or goal_id) != goal_id:
            continue
        raw_goal_ref = run.get("goal_ref")
        run_goal_ref = raw_goal_ref if isinstance(raw_goal_ref, Mapping) else None
        if goal_instance_id:
            if (
                run_goal_ref is None
                or run_goal_ref.get("goal_id") != goal_id
                or run_goal_ref.get("goal_instance_id") != goal_instance_id
            ):
                continue
        elif run_goal_ref is not None:
            continue
        generated_at = _parse_timestamp(run.get("generated_at"))
        unreadable_event_count += _note_unparseable_quota_stamp(run, generated_at, unreadable_reasons, runs_dir=runs_dir, goal_id=goal_id)
        if generated_at is None or generated_at < window_start:
            continue
        contribution, unreadable_reason = quota_slot_observation(
            run,
            runs_dir=runs_dir,
            goal_id=goal_id,
            runs_real=resolved_runs_dir,
        )
        if unreadable_reason is not None:
            # The index row claims a spend or a void that cannot be read back.
            # Counting it as no spend would silently hand the Goal fresh quota,
            # so the event is reported as an integrity failure instead.
            unreadable_event_count += 1
            unreadable_reasons.add(unreadable_reason)
            continue
        if contribution is None:
            continue
        kind, run_key, slots = contribution
        contributions.append((run_key, kind, slots))
        if kind == "spent":
            spend_event_count += 1
        else:
            void_event_count += 1

    payload["spent_slots"] = sum(net_quota_slot_spend(contributions).values())
    payload["spend_source"] = "runtime_events"
    payload["spend_event_count"] = spend_event_count
    if unreadable_event_count:
        payload["unreadable_event_count"] = unreadable_event_count
        payload["unreadable_event_reasons"] = sorted(unreadable_reasons)
    if void_event_count:
        payload["void_event_count"] = void_event_count
    return payload


def quota_with_unreadable_index_rows(quota: dict[str, object], count: int) -> dict[str, object]:
    """Report run-index rows that could not be read as unreadable quota events.

    A row that is not text cannot be classified, so it may hold a spend or a
    void. The remaining quota is then unknown, which ``quota_status`` already
    treats as a ledger integrity failure rather than a zero spend.
    """
    if count <= 0:
        return quota
    reasons = quota.get("unreadable_event_reasons")
    return {
        **quota,
        "unreadable_event_count": _int_number(quota.get("unreadable_event_count"), default=0) + count,
        "unreadable_event_reasons": sorted(
            {*(reasons if isinstance(reasons, list) else []), QUOTA_EVENT_UNREADABLE_EVENT_INVALID}
        ),
    }


def quota_status(
    goal: Mapping[str, object] | None,
    *,
    waiting_on: str | None = None,
    severity: str | None = None,
    lifecycle_phase: object = None,
    lifecycle_flags: object = None,
    status: object = None,
) -> dict[str, object]:
    payload = goal_quota_config(goal)
    raw_quota = _as_dict(goal.get("quota")) if goal else {}
    compute = _number(payload.get("compute"), default=DEFAULT_COMPUTE_QUOTA)
    spent_slots = _int_number(payload.get("spent_slots"), default=0)
    allowed_slots = _int_number(payload.get("allowed_slots"), default=0)
    unreadable_count = _int_number(payload.get("unreadable_event_count"), default=0)
    if goal_is_stopped(goal):
        state = "paused"
        reason = "goal is stopped by owner; automatic agent turns are paused"
        # Retain configured values even when re-projecting an already-stopped Goal row.
        cfg_compute = _clamp_compute(_number(raw_quota.get("configured_compute"), default=compute)) if "configured_compute" in raw_quota else compute
        cfg_slots = max(0, _int_number(raw_quota.get("configured_allowed_slots"), default=allowed_slots)) if "configured_allowed_slots" in raw_quota else allowed_slots
        payload.update(
            configured_compute=cfg_compute, configured_allowed_slots=cfg_slots,
            compute=0.0, allowed_slots=0, blocked_action_scope="automatic_agent_turns",
            goal_activation_state="stopped", pause_cause=AutomaticTurnPauseCause.GOAL_STOPPED.value,
        )
    elif compute <= 0:
        state = "paused"
        reason = "compute quota is 0; automatic agent turns are paused"
        payload["pause_cause"] = AutomaticTurnPauseCause.COMPUTE_QUOTA_ZERO.value
    elif severity == "high":
        state = "blocked_health"
        reason = "health or contract blocker must clear before compute is spent"
    elif unreadable_count > 0:
        # The spend ledger cannot read back an indexed quota event, so the
        # remaining quota is unknown. Failing open here would hand the Goal
        # back the spend it already used, so the Goal blocks until the
        # artifact is readable again.
        state = "blocked_health"
        reason = _unreadable_ledger_reason(unreadable_count)
        payload["blocked_action_scope"] = "automatic_agent_turns"
        if isinstance((reasons := payload.get("unreadable_event_reasons")), list) and reasons:
            payload["unreadable_event_reasons"] = list(reasons)
    elif waiting_on in {"user_or_controller", "controller"}:
        state = "operator_gate"
        reason = "operator gate blocks gated delivery; safe non-gated steering may continue"
        payload["blocked_action_scope"] = "gated_delivery"
        payload["safe_bypass_allowed"] = True
        payload["safe_bypass_policy"] = (
            "Do not execute agent_command, adapter work, write-control, production actions, "
            "or the gated path. A heartbeat may spend one bounded turn on read-only steering, "
            "analysis, documentation, or another priority-stack item that does not depend on this gate."
        )
    elif waiting_on == "external_evidence":
        state = "waiting"
        reason = "external evidence is still pending; do not spend delivery compute yet"
    elif waiting_on == "codex" and _has_focus_wait_marker(lifecycle_phase, lifecycle_flags, status):
        payload.update(_FOCUS_WAIT_FIELDS)
        return payload
    elif waiting_on == "codex":
        if spent_slots >= allowed_slots:
            state = "throttled"
            reason = f"{compute:g} compute quota spent {spent_slots}/{allowed_slots} slots in this window"
        else:
            state = "eligible"
            reason = f"{compute:g} compute quota; eligible for the next automatic agent turn"
    else:
        state = "waiting"
        reason = "no active Codex-ready work is currently selected"

    payload["state"] = state
    payload["reason"] = reason
    return payload


def _quota_sort_key(item: Mapping[str, object]) -> tuple[int, float, int, str]:
    quota = _as_dict(item.get("quota"))
    state = str(quota.get("state") or "waiting")
    state_index = QUOTA_STATE_ORDER.index(state) if state in QUOTA_STATE_ORDER else len(QUOTA_STATE_ORDER)
    compute = _number(quota.get("compute"), default=DEFAULT_COMPUTE_QUOTA)
    spent_slots = _int_number(quota.get("spent_slots"), default=0)
    return (state_index, -compute, spent_slots, str(item.get("goal_id") or ""))


def _compact_handoff_run(run: object) -> dict[str, object]:
    if not isinstance(run, dict):
        return {}
    return {field: run[field] for field in POST_HANDOFF_RUN_COMPACT_FIELDS if field in run}


def _compact_handoff_readiness(value: object) -> dict[str, object] | None:
    if not isinstance(value, dict):
        return None
    compact: dict[str, object] = {
        field: value[field] for field in HANDOFF_READINESS_COMPACT_FIELDS if field in value
    }
    if latest_run := _compact_handoff_run(value.get("post_handoff_latest_run")):
        compact["post_handoff_latest_run"] = latest_run
    recent_runs = [
        compact_run
        for run in _as_list(value.get("post_handoff_recent_runs"))
        if (compact_run := _compact_handoff_run(run))
    ]
    if recent_runs:
        compact["post_handoff_recent_runs"] = recent_runs[:3]
    return compact or None


def _unreadable_event_reasons(
    quota: Mapping[str, object], ledger_quota: Mapping[str, object] | None,
) -> list[str]:
    """Collect the validated reasons of the unreadable quota events.

    The projection that read the ledger owns the reasons; a projection that
    was built before the artifact broke may only have the count, so the ledger
    payload is the fallback. The result is validated against the known reason
    vocabulary so an unreadable reason cannot become free-form text in the
    public projection.
    """
    reasons: set[str] = set()
    for source in (quota, ledger_quota):
        if not isinstance(source, Mapping) or not isinstance((raw := source.get("unreadable_event_reasons")), list):
            continue
        for reason in raw:
            if (text := str(reason or "").strip()) in QUOTA_EVENT_UNREADABLE_REASONS:
                reasons.add(text)
    return sorted(reasons)


def _apply_unreadable_ledger_fail_closed(
    quota: dict[str, object], *, ledger_quota: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Keep an unreadable ledger event from reading as a spendable quota.

    The plan layer can reuse a quota projection that was built before the
    ledger event became unreadable, or reuse the raw ledger payload without
    re-deriving its state. Either way the unreadable count is the authority:
    the remaining quota is unknown, so the Goal must not look eligible.
    """
    unreadable_event_count = _int_number(quota.get("unreadable_event_count"), default=0)
    if unreadable_event_count <= 0 and isinstance(ledger_quota, Mapping):
        unreadable_event_count = _int_number(ledger_quota.get("unreadable_event_count"), default=0)
    if unreadable_event_count <= 0:
        return quota
    reasons = _unreadable_event_reasons(quota, ledger_quota)
    if str(quota.get("state") or "") == "blocked_health":
        # The Goal is already blocked, but the reasons still have to reach the
        # public projection: the count alone cannot say what to repair.
        if not reasons:
            return quota
        return {**quota, "unreadable_event_count": unreadable_event_count, "unreadable_event_reasons": reasons}
    blocked: dict[str, object] = {
        **quota,
        "state": "blocked_health",
        "reason": _unreadable_ledger_reason(unreadable_event_count),
        "blocked_action_scope": "automatic_agent_turns",
        "unreadable_event_count": unreadable_event_count,
    }
    if reasons:
        blocked["unreadable_event_reasons"] = reasons
    return blocked


def _is_health_blocker_attention(item: Mapping[str, object]) -> bool:
    return str(item.get("severity") or "") == "high" or str(item.get("todo_source") or "") == "unavailable"


def _quota_plan_goal_quota(
    *,
    attention: Mapping[str, object],
    project_asset: Mapping[str, object],
    goal: Mapping[str, object],
    waiting_on: str,
    lifecycle_phase: object,
    lifecycle_flags: object,
    status: object,
) -> dict[str, object]:
    health_blocked = _is_health_blocker_attention(attention)
    project_asset_quota = _as_dict(project_asset.get("quota"))
    raw_quota = _as_dict_or_none(attention.get("quota"))
    if raw_quota is None and not health_blocked:
        raw_quota = _as_dict_or_none(goal.get("quota"))
    if not goal_is_stopped(goal) and project_asset_quota:
        quota: dict[str, object] = {**(raw_quota or {}), **project_asset_quota}
    elif not goal_is_stopped(goal) and raw_quota is not None:
        quota = _quota_with_focus_wait_override(
            raw_quota, waiting_on=waiting_on, lifecycle_phase=lifecycle_phase,
            lifecycle_flags=lifecycle_flags, status=status,
        )
    else:
        # Stopped Goals have no attention-queue row, and high-severity or
        # unavailable-authority health blockers omit attention.quota. Re-derive
        # quota state instead of reusing run_history's contextless waiting row.
        severity = "high" if health_blocked else str(attention.get("severity") or "")
        quota = quota_status(
            goal, waiting_on=waiting_on, severity=severity,
            lifecycle_phase=lifecycle_phase, lifecycle_flags=lifecycle_flags, status=status,
        )
    quota = quota_with_handoff_outcome_floor(
        quota, waiting_on=waiting_on, project_asset=project_asset,
        handoff_readiness=_as_dict_or_none(attention.get("handoff_readiness")),
    )
    return _apply_unreadable_ledger_fail_closed(quota, ledger_quota=_as_dict_or_none(goal.get("quota")))


def build_quota_plan(
    status_payload: Mapping[str, object], *, mode: str = "status",
    registry_goals: Mapping[str, dict[str, object]] | None = None,
) -> dict[str, object]:
    queue_items = _dict_items(_as_dict(status_payload.get("attention_queue")).get("items"))
    queue_by_goal: dict[str, dict[str, object]] = {}
    for queue_item, synthetic in zip(queue_items, _synthetic_contract_mask(queue_items), strict=True):
        item_goal_id = str(queue_item.get("goal_id") or "")
        # The synthetic alert stays in health_items, outside the registered Goal namespace.
        if not item_goal_id or synthetic:
            continue
        existing = queue_by_goal.get(item_goal_id)
        if existing is not None and _is_health_blocker_attention(existing) and not _is_health_blocker_attention(queue_item):
            continue
        queue_by_goal[item_goal_id] = queue_item
    health_items = [item for item in queue_items if not isinstance(item.get("quota"), dict)]
    run_goals = _dict_items(_as_dict(status_payload.get("run_history")).get("goals"))
    status_goal_by_id = {
        str(goal.get("id") or ""): goal for goal in _dict_items(status_payload.get("goals")) if goal.get("id")
    }
    if registry_goals is None:
        registry_goals = _registry_goal_by_id(status_payload)
    groups: dict[str, list[dict[str, object]]] = {state: [] for state in QUOTA_STATE_ORDER}
    groups["unknown"] = []

    for goal in run_goals:
        if not goal.get("registry_member"):
            continue
        goal_id = str(goal.get("id") or "")
        status_goal = status_goal_by_id.get(goal_id) or registry_goals.get(goal_id) or {}
        attention = queue_by_goal.get(goal_id, {})
        project_asset = _as_dict(attention.get("project_asset"))
        latest = _goal_latest_run(goal)
        waiting_on = attention.get("waiting_on") or "none"
        lifecycle_phase = attention.get("lifecycle_phase") or goal.get("lifecycle_phase")
        lifecycle_flags = attention.get("lifecycle_flags") or goal.get("lifecycle_flags")
        status = attention.get("status") or goal.get("status")
        control_plane = (
            compact_control_plane_policy(attention.get("control_plane"))
            or compact_control_plane_policy(project_asset.get("control_plane"))
            or compact_control_plane_policy(goal.get("control_plane"))
        )
        quota = _quota_plan_goal_quota(
            attention=attention, project_asset=project_asset, goal=goal,
            waiting_on=str(waiting_on or ""), lifecycle_phase=lifecycle_phase,
            lifecycle_flags=lifecycle_flags, status=status,
        )
        state = str(quota.get("state") or "waiting")
        item: dict[str, object] = {
            "goal_id": goal_id, "status": status, "lifecycle_phase": lifecycle_phase,
            "lifecycle_flags": lifecycle_flags, "waiting_on": waiting_on,
            "severity": attention.get("severity") or "info",
            "source": attention.get("source") or "run_history",
            "recommended_action": (
                project_asset.get("next_action") or attention.get("recommended_action")
                or latest.get("recommended_action")
            ),
            "adapter_kind": goal.get("adapter_kind"), "adapter_status": goal.get("adapter_status"),
            "repo": (
                goal.get("repo") or goal.get("project") or goal.get("root")
                or status_goal.get("repo") or status_goal.get("project") or status_goal.get("root")
            ),
            "coordination": _as_dict_or_none(goal.get("coordination")),
            "explore_graph": _as_dict_or_none(goal.get("explore_graph")),
            "spawn_policy": _as_dict_or_none(goal.get("spawn_policy")),
            "guards": _as_list(goal.get("guards")), "next_probe": goal.get("next_probe"),
            "latest_run_generated_at": latest.get("generated_at"), "quota": quota,
        }
        workspace_guard_policy = _as_dict_or_none(goal.get("workspace_guard_policy"))
        if workspace_guard_policy is None:
            workspace_guard_policy = _as_dict_or_none(status_goal.get("workspace_guard_policy"))
        if workspace_guard_policy:
            item["workspace_guard_policy"] = workspace_guard_policy
        if control_plane:
            item["control_plane"] = control_plane
        if project_asset:
            item["project_asset"] = project_asset
            item["project_asset_source"] = "project_asset"
        else:
            item["project_asset_source"] = "legacy_raw_fallback"
        for optional_field in _PLAN_ATTENTION_OPTIONAL_FIELDS:
            if optional_field not in attention:
                continue
            if optional_field == "handoff_readiness":
                if compact_handoff := _compact_handoff_readiness(attention[optional_field]):
                    item[optional_field] = compact_handoff
            else:
                item[optional_field] = attention[optional_field]
        groups.setdefault(state, []).append(item)

    for state_items in groups.values():
        state_items.sort(key=_quota_sort_key)

    next_automatic_turn = next(iter(groups["eligible"]), None)
    states: dict[str, int] = {state: len(groups[state]) for state in QUOTA_STATE_ORDER}
    if groups.get("unknown"):
        states["unknown"] = len(groups["unknown"])
    summary: _QuotaPlanSummary = {
        "registered_goals": sum(states.values()), "health_blockers": len(health_items),
        "next_automatic_turn": next_automatic_turn.get("goal_id") if next_automatic_turn else None,
        "states": states,
    }
    result: dict[str, object] = {
        "ok": status_payload.get("ok"), "mode": mode, "registry": status_payload.get("registry"),
        "runtime_root": status_payload.get("runtime_root"), "goal_count": status_payload.get("goal_count"),
        "run_count": status_payload.get("run_count"), "summary": summary,
        "next_automatic_turn": next_automatic_turn, "groups": groups, "health_items": health_items,
    }
    return _describe_quota_observation(result, status_payload, mode=mode)


def _describe_quota_observation(
    result: dict[str, object], status_payload: Mapping[str, object], *, mode: str,
) -> dict[str, object]:
    """Carry read-only selection and source proof without changing execution plans."""
    if mode not in {"status", "plan"}:
        return result
    goal_filter = status_payload.get("goal_filter")
    if goal_filter:
        result["goal_filter"] = goal_filter
        groups = _as_dict(result.get("groups"))
        if not any(
            item.get("goal_id") == goal_filter
            for group in groups.values()
            for item in _dict_items(group)
        ):
            result.update(
                ok=False, status="goal_not_found",
                reason="goal is not present in the registered quota plan",
                recommended_action="run `loopx registry` and connect or sync the selected goal",
            )
    if isinstance(status_payload.get("projection_envelope"), dict):
        # Freshness and coverage remain owned by the typed status envelope,
        # including when this observation was served from an explicit cache.
        result["status_projection_envelope"] = status_payload["projection_envelope"]
    return result


def _build_quota_plan_for_goal(
    status_payload: dict[str, object], *, goal_id: str,
    registry_goals: Mapping[str, dict[str, object]] | None = None,
) -> tuple[dict[str, object], bool]:
    plan = build_quota_plan(status_payload, mode="should-run", registry_goals=registry_goals)
    return plan, _goal_status_health_ok(status_payload, goal_id=goal_id, fallback=bool(plan.get("ok")))


def build_quota_should_run(
    status_payload: dict[str, object],
    *,
    goal_id: str,
    agent_id: str | None = None,
    available_capabilities: object = None,
    include_scheduler_detail: bool = False,
    include_agent_todo_detail: bool = False,
    automatic_todo_ids: tuple[str, ...] = (),
    codex_app_current_rrule: object = None,
    codex_app_automation_id: object = None,
    scheduler_execution_context: Mapping[str, object] | SchedulerExecutionContextResolution | None = None,
    operator_inbox_urgency_projector: Callable[..., dict[str, object]] | None = None,
    receipt_bound_todo_id: str | None = None,
    requested_action_todo_id: str | None = None,
    native_validation_scope: str | None = None,
    retained_action_selection_todo_id: str | None = None,
    receipt_bound_monitor_phase: ReceiptBoundMonitorPhase | None = None,
    receipt_bound_replay_phase: ReceiptBoundReplayPhase | None = None,
    receipt_bound_terminal_phase: ReceiptBoundTerminalPhase | None = None,
    receipt_bound_replan_obligation_id: str | None = None,
    receipt_bound_replan_guard_scoped: bool = False,
    receipt_event: Mapping[str, object] | None = None,
    receipt_bound_replan_execution_pending: bool = False,
    receipt_bound_successor_replan: bool = False,
    receipt_bound_guard_recorded_at: str | None = None,
    receipt_bound_guard_turn_instance_id: str | None = None,
    receipt_bound_replan_review: Mapping[str, object] | None = None,
    turn_instance_id: str | None = None,
    execution_turn_instance_id: str | None = None,
    quota_preview: bool = False,
    runtime_root: str | Path | None = None,
    workspace_path: Path | None = None,
    goal_ref: Mapping[str, object] | None = None,
    authoritative_fallback_todo_items: FallbackTodoSource = None,
    app_scheduler_state_observer: Callable[[Mapping[str, object]], None] | None = None,
    reuse_fresh_canonical_snapshot: bool = False,
    host_turn_interrupt: Mapping[str, object] | None = None,
) -> dict[str, object]:
    from .control_plane.quota.should_run import build_quota_should_run as _build_quota_should_run

    def read_explore_context(read_goal_id: str, read_agent_id: str | None) -> dict[str, object] | None:
        from .capabilities.explore.turn_context import read_replan_explore_context

        return read_replan_explore_context(
            source_status=status_payload, goal_id=read_goal_id, agent_id=read_agent_id,
            # A retained choice can order Explore cards before receipt creation.
            preferred_yardstick_todo_id=(
                receipt_bound_todo_id or requested_action_todo_id or retained_action_selection_todo_id
            ),
        )

    return _build_quota_should_run(
        status_payload, goal_id=goal_id, agent_id=agent_id,
        available_capabilities=available_capabilities, include_scheduler_detail=include_scheduler_detail,
        automatic_todo_ids=automatic_todo_ids,
        include_agent_todo_detail=include_agent_todo_detail, codex_app_current_rrule=codex_app_current_rrule,
        codex_app_automation_id=codex_app_automation_id, scheduler_execution_context=scheduler_execution_context,
        operator_inbox_urgency_projector=operator_inbox_urgency_projector,
        receipt_bound_todo_id=receipt_bound_todo_id, requested_action_todo_id=requested_action_todo_id,
        native_validation_scope=native_validation_scope,
        retained_action_selection_todo_id=retained_action_selection_todo_id,
        receipt_bound_monitor_phase=receipt_bound_monitor_phase,
        receipt_bound_replay_phase=receipt_bound_replay_phase,
        receipt_bound_terminal_phase=receipt_bound_terminal_phase,
        receipt_bound_replan_obligation_id=receipt_bound_replan_obligation_id,
        receipt_bound_replan_guard_scoped=receipt_bound_replan_guard_scoped,
        receipt_event=receipt_event,
        receipt_bound_replan_execution_pending=receipt_bound_replan_execution_pending,
        receipt_bound_successor_replan=receipt_bound_successor_replan,
        receipt_bound_guard_recorded_at=receipt_bound_guard_recorded_at,
        receipt_bound_guard_turn_instance_id=receipt_bound_guard_turn_instance_id,
        receipt_bound_replan_review=receipt_bound_replan_review, turn_instance_id=turn_instance_id,
        execution_turn_instance_id=execution_turn_instance_id,
        quota_preview=quota_preview,
        runtime_root=runtime_root, workspace_path=workspace_path, goal_ref=goal_ref,
        authoritative_fallback_todo_items=authoritative_fallback_todo_items,
        replan_explore_reader=read_explore_context, app_scheduler_state_observer=app_scheduler_state_observer,
        reuse_fresh_canonical_snapshot=reuse_fresh_canonical_snapshot,
        host_turn_interrupt=host_turn_interrupt,
    )


def build_quota_slot_preview(
    status_payload: dict[str, object],
    *,
    goal_id: str,
    slots: int = 1,
    agent_id: str | None = None,
    workspace_path: Path | None = None,
    available_capabilities: object = None,
    scheduler_execution_context: Mapping[str, object] | SchedulerExecutionContextResolution | None = None,
    operator_inbox_urgency_projector: Callable[..., dict[str, object]] | None = None,
    todo_id: str | None = None,
    replan_obligation_id: str | None = None,
    turn_instance_id: str | None = None,
    effect_ref: str | None = None,
    source: str = DEFAULT_SLOT_SPEND_SOURCE,
    registry_path: Path | None = None,
    goal_ref: Mapping[str, object] | None = None,
) -> dict[str, object]:
    from .control_plane.quota import slot_accounting, spend_commit

    safe_goal_id = _validate_goal_id_path_segment(str(goal_id or ""))
    legacy = registry_path is not None and goal_ref is None
    epochs, basis = spend_commit.quota_spend_index_basis(
        status_payload, goal_id=safe_goal_id, legacy=legacy,
    )
    registry = None
    if legacy:
        from .control_plane.goals.activation_service import registry_lifetime_facts
        from .control_plane.projects.registry_codec import load_project_registry, require_runtime_compatible_project_registry

        registry = load_project_registry(registry_path)
        require_runtime_compatible_project_registry(registry, operation="quota slot preview")

    def _decision(payload: dict[str, object]) -> dict[str, object]:
        return build_quota_should_run(
            payload, goal_id=safe_goal_id, agent_id=agent_id,
            available_capabilities=available_capabilities,
            scheduler_execution_context=scheduler_execution_context,
            operator_inbox_urgency_projector=operator_inbox_urgency_projector,
        )

    preview: dict[str, object] = slot_accounting.build_quota_slot_preview_for_decision(
        status_payload, goal_id=safe_goal_id, slots=slots, agent_id=agent_id,
        workspace_path=workspace_path, before=_decision(status_payload), after_decision=_decision,
        quota_status_builder=quota_status, self_repair_spend_actions=SELF_REPAIR_SPEND_ACTIONS,
        todo_id=todo_id, replan_obligation_id=replan_obligation_id, turn_instance_id=turn_instance_id,
        source=source, registry_path=registry_path, goal_ref=goal_ref,
    )
    if preview.get("ok") and epochs is not None:
        preview.update(basis)
        if registry is not None and registry_path is not None:
            if "expected_goal_lifetime" not in preview:
                preview["expected_goal_lifetime"] = registry_lifetime_facts(registry, safe_goal_id, registry_path)
            # Only the original observation can supply the membership epoch.
            if (agent := spend_commit.spend_preview_agent(preview)) and (epoch := epochs.get(agent)):
                preview["expected_agent_generation"] = epoch
    return preview if not effect_ref else {**preview, "effect_ref": str(effect_ref).strip()}


def record_quota_scheduler_ack(
    status_payload: dict[str, object],
    *,
    goal_id: str,
    execute: bool = False,
    agent_id: str | None = None,
    available_capabilities: object = None,
    surface: str = CODEX_APP_SURFACE,
    state_key: str | None = None,
    applied_rrule: str | None = None,
    reset_token: str | None = None,
    identity_signature: str | None = None,
    reason_summary: str | None = None,
    use_current_hint: bool = False,
    host_match_observed: bool = False,
    scheduler_execution_context: Mapping[str, object] | SchedulerExecutionContextResolution | None = None,
    operator_inbox_urgency_projector: Callable[..., dict[str, object]] | None = None,
    before_decision: Mapping[str, object] | None = None,
    turn_instance_id: str | None = None,
    goal_ref: Mapping[str, object] | None = None,
    registry_path: Path | None = None,
) -> dict[str, object]:
    safe_goal_id = _validate_goal_id_path_segment(str(goal_id or ""))
    safe_agent_id = normalize_todo_claimed_by(agent_id)
    before = (
        dict(before_decision)
        if isinstance(before_decision, Mapping)
        else build_quota_should_run(
            status_payload, goal_id=safe_goal_id, agent_id=safe_agent_id,
            available_capabilities=available_capabilities,
            codex_app_current_rrule=(applied_rrule if host_match_observed else None),
            scheduler_execution_context=scheduler_execution_context,
            operator_inbox_urgency_projector=operator_inbox_urgency_projector,
        )
    )
    raw_runtime_root = status_payload.get("runtime_root")
    if not raw_runtime_root:
        raise ValueError("status payload does not include runtime_root")
    return record_quota_scheduler_ack_for_decision(
        before, runtime_root=Path(str(raw_runtime_root)).expanduser(),
        goal_id=safe_goal_id, agent_id=safe_agent_id, execute=execute,
        surface=str(surface or CODEX_APP_SURFACE).strip() or CODEX_APP_SURFACE,
        state_key=str(state_key).strip() if state_key is not None else None,
        applied_rrule=applied_rrule, reset_token=reset_token,
        identity_signature=identity_signature, reason_summary=reason_summary,
        use_current_hint=use_current_hint, host_match_observed=host_match_observed,
        turn_instance_id=turn_instance_id,
        goal_ref=goal_ref,
        registry_path=registry_path,
    )


def build_quota_slot_spend_event(
    preview: dict[str, object], *, source: str = DEFAULT_SLOT_SPEND_SOURCE, generated_at: str | None = None,
) -> dict[str, object]:
    from .control_plane.quota.spend_commit import (
        build_quota_slot_spend_event as _build_quota_slot_spend_event,
    )
    return _build_quota_slot_spend_event(
        preview, self_repair_spend_actions=SELF_REPAIR_SPEND_ACTIONS,
        source=source, generated_at=generated_at,
    )

def record_quota_monitor_poll(
    status_payload: dict[str, object],
    *,
    goal_id: str,
    registry_path: Path | None = None,
    execute: bool = False,
    source: str = DEFAULT_SLOT_SPEND_SOURCE,
    reason_summary: str | None = None,
    agent_id: str | None = None,
    available_capabilities: object = None,
    todo_id: str | None = None,
    target_key: str | None = None,
    result_hash: str | None = None,
    material_change: bool = False,
    material_change_scope: str | None = None,
    cadence: str | None = None,
    next_due_at: str | None = None,
    next_agent_todo: str | None = None,
    next_action_kind: str | None = None,
    next_task_repository: str | None = None,
    next_required_capabilities: list[str] | None = None,
    next_continuation_policy: str | None = None,
    next_target_key: str | None = None,
    next_user_todo: str | None = None,
    next_user_task_class: str | None = None,
    next_claimed_by: str | None = None,
    next_agent_priority: str | None = None,
    next_user_priority: str | None = None,
    task_lease_idempotency_key: str | None = None,
    task_lease_expected_version: int | None = None,
    use_current_task_lease: bool = False,
    turn_instance_id: str | None = None,
    receipt_bound_todo_id: str | None = None,
    scheduler_execution_context: Mapping[str, object] | SchedulerExecutionContextResolution | None = None,
    operator_inbox_urgency_projector: Callable[..., dict[str, object]] | None = None,
    bounded_research_frontier_projector: Callable[..., Mapping[str, object] | None] | None = None,
    status_reloader: Callable[[], dict[str, object]] | None = None,
    goal_ref: Mapping[str, object] | None = None,
) -> dict[str, object]:
    safe_goal_id = _validate_goal_id_path_segment(str(goal_id or ""))
    normalized_requested_todo_id = normalize_todo_id(todo_id) if todo_id else None
    normalized_receipt_todo_id = normalize_todo_id(receipt_bound_todo_id) if receipt_bound_todo_id else None
    raw_runtime_root = status_payload.get("runtime_root")
    runtime_root = Path(str(raw_runtime_root)).expanduser() if raw_runtime_root else None

    def should_run(current_status: dict[str, object]) -> dict[str, object]:
        decision_status = current_status
        if bounded_research_frontier_projector is not None and (
            current_runtime_root := current_status.get("runtime_root")
        ):
            frontier = bounded_research_frontier_projector(
                runtime_root=Path(str(current_runtime_root)).expanduser(),
                goal_id=safe_goal_id, agent_id=agent_id, status_payload=current_status,
            )
            if isinstance(frontier, Mapping):
                decision_status = {**current_status, "bounded_research_frontier": dict(frontier)}
        # Automatic stall writeback must see the same receipt-owned wait as
        # live selection. Keep the canonical Todo and monitor clocks untouched;
        # re-evaluate after writeback so an expired/superseded wait is not kept.
        decision_status = overlay_active_turn_retries(
            decision_status, goal_id=safe_goal_id, agent_id=agent_id, observed_at=now_utc_iso(),
        )
        return build_quota_should_run(
            decision_status, goal_id=safe_goal_id, agent_id=agent_id,
            available_capabilities=available_capabilities,
            scheduler_execution_context=scheduler_execution_context,
            operator_inbox_urgency_projector=operator_inbox_urgency_projector,
            receipt_bound_todo_id=normalized_receipt_todo_id, goal_ref=goal_ref,
        )

    before = should_run(status_payload)
    recovery_effect_id = None
    normalized_observation_todo_id = normalized_requested_todo_id
    if normalized_observation_todo_id is None:
        normalized_observation_todo_id, recovery_effect_id = resolve_monitor_poll_target(
            registry_path=registry_path, runtime_root=runtime_root, goal_id=safe_goal_id,
            target_key=target_key, before=before, turn_instance_id=turn_instance_id,
            execute=execute, goal_ref=goal_ref,
        )
    auxiliary_settlement_todo = None
    if (
        normalized_receipt_todo_id
        and normalized_observation_todo_id
        and normalized_observation_todo_id != normalized_receipt_todo_id
        and registry_path is not None
    ):
        # Discovery/selection is an open-work projection, not the committed
        # Turn's lifecycle authority. Read the exact bound record, including
        # completed history; TS monitor admission owns its interpretation.
        from .control_plane.todos.list_readback import list_goal_todos

        auxiliary_settlement_todo = list_goal_todos(
            registry_path=registry_path, runtime_root_arg=str(runtime_root) if runtime_root else None,
            goal_id=safe_goal_id, todo_id=normalized_receipt_todo_id, role="agent",
        ).get("todo")
    effective_todo_id = normalized_observation_todo_id or (normalized_receipt_todo_id if not target_key else None)
    result: dict[str, object] = record_quota_monitor_poll_for_decision(
        before, status_payload, goal_id=safe_goal_id,
        after_decision=should_run, registry_path=registry_path, execute=execute, source=source,
        reason_summary=reason_summary, agent_id=agent_id, settlement_todo_id=normalized_receipt_todo_id,
        auxiliary_settlement_todo=auxiliary_settlement_todo, todo_id=effective_todo_id,
        target_key=target_key, result_hash=result_hash, material_change=material_change,
        material_change_scope=material_change_scope, cadence=cadence, next_due_at=next_due_at,
        next_agent_todo=next_agent_todo, next_action_kind=next_action_kind,
        next_task_repository=next_task_repository, next_required_capabilities=next_required_capabilities,
        next_continuation_policy=next_continuation_policy, next_target_key=next_target_key,
        next_user_todo=next_user_todo, next_user_task_class=next_user_task_class,
        next_claimed_by=next_claimed_by, next_agent_priority=next_agent_priority,
        next_user_priority=next_user_priority, task_lease_idempotency_key=task_lease_idempotency_key,
        task_lease_expected_version=task_lease_expected_version, use_current_task_lease=use_current_task_lease,
        turn_instance_id=turn_instance_id, status_reloader=status_reloader, goal_ref=goal_ref,
        recovery_effect_id=recovery_effect_id,
        todo_id_explicit=normalized_requested_todo_id is not None,
    )
    continuation = result.get("turn_continuation")
    if (
        result.get("ok") is True
        and isinstance(continuation, Mapping)
        and continuation.get("settlement_binding_matches_observation") is False
    ):
        attach_auxiliary_monitor_settlement_resume(
            result, runtime_root=runtime_root, registry_path=registry_path, goal_id=safe_goal_id,
            agent_id=agent_id, todo_id=normalized_receipt_todo_id, turn_instance_id=turn_instance_id,
            available_capabilities=available_capabilities, goal_ref=goal_ref,
        )
    return result


def build_quota_slot_void_preview(
    status_payload: dict[str, object],
    *,
    goal_id: str,
    voided_run_generated_at: str,
    agent_id: str | None = None,
    operator_inbox_urgency_projector: Callable[..., dict[str, object]] | None = None,
) -> dict[str, object]:
    from .control_plane.quota.slot_accounting import (
        build_quota_slot_void_preview_for_decision,
        normalize_quota_void_goal_id as _normalize_quota_void_goal_id,
    )

    safe_goal_id = _normalize_quota_void_goal_id(goal_id)
    before = build_quota_should_run(
        status_payload, goal_id=safe_goal_id, agent_id=agent_id,
        operator_inbox_urgency_projector=operator_inbox_urgency_projector,
    )
    return build_quota_slot_void_preview_for_decision(
        status_payload, goal_id=safe_goal_id, voided_run_generated_at=voided_run_generated_at, before=before,
    )


def void_quota_slot(
    status_payload: dict[str, object],
    *,
    goal_id: str,
    voided_run_generated_at: str,
    execute: bool = False,
    source: str = DEFAULT_SLOT_SPEND_SOURCE,
    reason_summary: str | None = None,
    agent_id: str | None = None,
    operator_inbox_urgency_projector: Callable[..., dict[str, object]] | None = None,
    registry_path: Path | None = None,
    goal_ref: Mapping[str, object] | None = None,
) -> dict[str, object]:
    from .control_plane.quota.slot_accounting import (
        commit_quota_slot_void,
        normalize_quota_void_goal_id as _normalize_quota_void_goal_id,
    )

    safe_goal_id = _normalize_quota_void_goal_id(goal_id)
    before = build_quota_should_run(
        status_payload, goal_id=safe_goal_id, agent_id=agent_id,
        operator_inbox_urgency_projector=operator_inbox_urgency_projector,
    )
    return commit_quota_slot_void(
        status_payload, goal_id=safe_goal_id, voided_run_generated_at=voided_run_generated_at,
        before=before, execute=execute, source=source, reason_summary=reason_summary,
        registry_path=registry_path, goal_ref=goal_ref,
    )


def _spend_slot_reply(
    *,
    ok: bool,
    execute: bool,
    goal_id: str,
    reason: str,
    goal_ref: Mapping[str, object] | None = None,
    identity: SettlementIdentity | None = None,
    settlement_result: SettlementResult[_T] | None = None,
    **extra: object,
) -> dict[str, object]:
    payload: dict[str, object] = {
        "ok": ok, "mode": "spend-slot", "dry_run": not execute, "appended": False,
        "goal_id": goal_id, **extra, "reason": reason,
    }
    if identity is not None:
        payload.update(
            agent_id=identity.agent_id, todo_id=identity.todo_id,
            replan_obligation_id=identity.replan_obligation_id,
            turn_instance_id=identity.turn_instance_id, settlement_identity=identity.as_dict(),
        )
    if settlement_result is not None:
        payload["settlement_result"] = settlement_result_payload(settlement_result)
    if goal_ref is not None:
        payload["goal_ref"] = dict(goal_ref)
    return payload


def _settlement_identity_failure(
    result: SettlementResult[SettlementIdentity],
    *,
    execute: bool,
    goal_id: str,
    fallback_reason: str,
) -> dict[str, object] | None:
    if result.failure is None and result.value is not None:
        return None
    return _spend_slot_reply(
        ok=False, execute=execute, goal_id=goal_id, settlement_result=result,
        reason=result.failure.reason if result.failure is not None else fallback_reason,
    )


def spend_quota_slot(
    status_payload: dict[str, object],
    *,
    _publication_binding: object | None = None,
    goal_id: str,
    slots: int = 1,
    execute: bool = False,
    source: str | None = None,
    agent_id: str | None = None,
    workspace_path: Path | None = None,
    available_capabilities: object = None,
    scheduler_execution_context: Mapping[str, object] | SchedulerExecutionContextResolution | None = None,
    operator_inbox_urgency_projector: Callable[..., dict[str, object]] | None = None,
    todo_id: str | None = None,
    replan_obligation_id: str | None = None,
    turn_instance_id: str | None = None,
    effect_ref: str | None = None,
    registry_path: Path | None = None,
    goal_ref: Mapping[str, object] | None = None,
) -> dict[str, object]:
    from .control_plane.effect_runtime import EffectRuntimeResponseAmbiguous
    from .control_plane.goals import turn_publication
    from .control_plane.goals.first_party_host_admission import FirstPartyHostRuntimeRejected
    from .control_plane.quota import slot_accounting, spend_commit
    from .control_plane.todos.quota_selection import StaleCanonicalQuotaSourceError
    from .rollout_event_log import confirm_rollout_replay

    turn_publication.require_publication_binding(_publication_binding)
    safe_goal_id = _validate_goal_id_path_segment(str(goal_id or ""))
    normalized_effect_ref = str(effect_ref or "").strip()
    raw_runtime_root = status_payload.get("runtime_root")
    runtime_root = Path(str(raw_runtime_root)).expanduser() if raw_runtime_root else None
    if effect_ref is not None and not normalized_effect_ref:
        return _spend_slot_reply(ok=False, execute=execute, goal_id=safe_goal_id,
                                 reason="effect_ref must be a non-empty string when provided")
    if normalized_effect_ref and not turn_instance_id:
        if runtime_root is None:
            return _spend_slot_reply(
                ok=False, execute=execute, goal_id=safe_goal_id, effect_ref=normalized_effect_ref,
                reason="effect-bound quota spend requires runtime_root",
            )
        replay = spend_commit.replay_quota_spend_by_effect_ref(
            runtime_root, goal_id=safe_goal_id, effect_ref=normalized_effect_ref,
            agent_id=agent_id, read_only=not execute, registry_path=registry_path, goal_ref=goal_ref,
            spend_request={"slots": slots, "source": source, "todo_id": todo_id,
                           "replan_obligation_id": replan_obligation_id},
        )
        if replay.get("replay_found"):
            accepted = replay.get("ok") is True
            return _spend_slot_reply(
                ok=accepted, execute=execute, goal_id=safe_goal_id, effect_ref=normalized_effect_ref,
                reason=str(replay["reason"]), goal_ref=goal_ref if accepted else None,
                **({"idempotent_replay": True, "agent_id": replay.get("agent_id")} if accepted else {}),
            )
    source = DEFAULT_SLOT_SPEND_SOURCE if source is None else source
    if turn_instance_id and source not in TURN_SCOPED_SLOT_SPEND_SOURCES:
        return _spend_slot_reply(
            ok=False, execute=execute, goal_id=safe_goal_id,
            reason="turn-scoped settlement is valid only for heartbeat or visible-goal spend",
        )
    recover_unbound_visible_goal = (
        source == VISIBLE_GOAL_SLOT_SPEND_SOURCE and not todo_id and not replan_obligation_id
    )
    infer_turn = not turn_instance_id and (
        source == DEFAULT_SLOT_SPEND_SOURCE or recover_unbound_visible_goal
    )
    identity = None
    settlement_readback = None
    spend_request: dict[str, object] = {"slots": slots, "source": source}
    if runtime_root is not None and (turn_instance_id or infer_turn):
        settlement_readback = read_quota_spend_precheck(
            runtime_root, goal_id=safe_goal_id, agent_id=agent_id, todo_id=todo_id,
            turn_instance_id=None if infer_turn else turn_instance_id,
            replan_obligation_id=None if infer_turn else replan_obligation_id,
            infer_turn_instance_id=infer_turn,
            allow_unbound_binding=infer_turn and recover_unbound_visible_goal,
            registry_path=registry_path, goal_ref=goal_ref, spend_request={**spend_request, "execute": execute},
        )
        if not infer_turn and settlement_readback is None:
            raise RuntimeError("exact settlement readback unexpectedly returned not-found")
    if settlement_readback is not None:
        if failure_reply := _settlement_identity_failure(
            settlement_readback.identity, execute=execute, goal_id=safe_goal_id,
            fallback_reason=("persisted heartbeat settlement has no identity" if infer_turn
                             else "turn-scoped spend has no settlement identity"),
        ):
            return failure_reply
        identity = settlement_readback.identity.value
        assert identity is not None
        if infer_turn:
            turn_instance_id = identity.turn_instance_id
            if recover_unbound_visible_goal:
                todo_id = identity.todo_id
                replan_obligation_id = identity.replan_obligation_id
        if (refusal := settlement_readback.spend_request_rejection) is not None:
            return _spend_slot_reply(
                ok=False, execute=execute, goal_id=safe_goal_id,
                settlement_identity=identity.as_dict(), settlement_result=refusal,
                reason=refusal.failure.reason if refusal.failure else "invalid original Turn spend",
            )
        spent_result = settlement_readback.settlement
        if spent_result.failure is None:
            progress = _as_dict(settlement_readback.progress)
            no_spend = progress.get("no_spend") is True or (
                progress.get("closeout_kind") == "capability_duty_retired_no_spend"
            )
            if execute and not no_spend and not confirm_rollout_replay(runtime_root, safe_goal_id):
                return _spend_slot_reply(
                    ok=False, execute=execute, goal_id=safe_goal_id, goal_ref=goal_ref,
                    identity=identity, receipt_repair_required=True,
                    reason="quota receipt sync failed; retry the same Turn settlement",
                )
            return _spend_slot_reply(
                ok=True, execute=execute, goal_id=safe_goal_id, goal_ref=goal_ref,
                identity=identity, settlement_result=spent_result, idempotent_replay=True,
                reason=(
                    "exact Turn closeout replayed without a quota debit"
                    if no_spend
                    else "quota spend receipt replayed for the same settlement identity"
                ),
                **({"settlement_progress": settlement_readback.progress} if no_spend else {}),
            )
        if settlement_readback.spend_run_present:
            # The precheck verified these terms against the retained debit.
            # Carry them to the existing receipt writer without charging again.
            return _spend_slot_reply(
                ok=True, execute=execute, goal_id=safe_goal_id, goal_ref=goal_ref,
                identity=identity, settlement_result=spent_result,
                receipt_repair_required=bool(execute), **spend_request,
                reason="quota spend run exists; repair its missing settlement receipt",
            )
    try:
        admission = None
        if execute and identity is not None:
            admission = turn_publication.standalone_spend_admission(registry_path, safe_goal_id, agent_id, goal_ref)
        preview = build_quota_slot_preview(
            status_payload, goal_id=safe_goal_id, slots=slots, agent_id=agent_id,
            workspace_path=workspace_path, available_capabilities=available_capabilities,
            scheduler_execution_context=scheduler_execution_context,
            operator_inbox_urgency_projector=operator_inbox_urgency_projector,
            todo_id=todo_id, replan_obligation_id=replan_obligation_id,
            turn_instance_id=turn_instance_id, effect_ref=normalized_effect_ref or None,
            source=source, registry_path=registry_path, goal_ref=goal_ref,
        )
    except StaleCanonicalQuotaSourceError:
        # Preview has not entered the debit writer. A later exception cannot make that claim.
        action = (
            "Rerun quota should-run with the original Turn identity. Execute only its current settlement_owed command, if present."
            if identity is not None and execute else "Repeat the preview with fresh status and the original request parameters.")
        reply = _spend_slot_reply(
            ok=False, execute=execute, goal_id=safe_goal_id, goal_ref=goal_ref, identity=identity,
            error_code=StaleCanonicalQuotaSourceError.code, recommended_action=action,
            reason="The canonical source changed during the spend preview.")
        if normalized_effect_ref:
            reply["effect_ref"] = normalized_effect_ref
        return reply
    # A different writer can leave a visible writeback before syncing it.
    # Confirm the matched Turn log before publishing a new debit.
    if execute and preview.get("ok") and preview.get("settlement_identity") is not None:
        if runtime_root is None or not confirm_rollout_replay(runtime_root, safe_goal_id):
            return _spend_slot_reply(
                ok=False, execute=execute, goal_id=safe_goal_id, goal_ref=goal_ref,
                identity=identity, receipt_repair_required=True,
                reason="writeback receipt sync failed; retry the same Turn settlement",
            )
    try:
        with turn_publication.turn_publication_scope(admission, recovering=False, revalidate_spend=True):
            return slot_accounting.record_quota_slot_spend_from_preview(
                preview, status_payload, goal_id=safe_goal_id, execute=execute,
                source=source, registry_path=registry_path, goal_ref=goal_ref, settlement_identity=identity,
            )
    except FirstPartyHostRuntimeRejected as error:
        if _publication_binding is not None:
            raise  # The Turn executor owns its original admission failure.
        return _spend_slot_reply(
            ok=False, execute=execute, goal_id=safe_goal_id, identity=identity,
            reason=str(error), error_code=error.code,
        )
    except EffectRuntimeResponseAmbiguous as ambiguous:
        if not execute:
            raise
        try:
            recovered = spend_commit.verify_committed_quota_spend_from_preview(
                preview, status_payload, goal_id=safe_goal_id,
                source=source, registry_path=registry_path, goal_ref=goal_ref,
            )
        except ValueError:
            raise
        except Exception:
            raise ambiguous from None
        if recovered is not None:
            return recovered
        raise
