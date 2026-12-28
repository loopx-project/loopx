from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Callable, cast

from ..effect_runtime import effect_runtime_projection_result
from .time import now_utc

DECISION_FRESHNESS_WINDOW_DAYS = 7
DECISION_FRESHNESS_ITEM_LIMIT = 12
DECISION_FRESHNESS_WARNING_ITEM_LIMIT = 3
DECISION_FRESHNESS_PROXY_NOTE = (
    "checkpointed decision freshness projection; rebase old decisions at the decision point before reuse"
)
DECISION_FRESHNESS_WARNING_MESSAGE = (
    "decision-point rebase required before reusing sampled reward/gate state; "
    "refresh registry, ACTIVE_GOAL_STATE, quota, policy, and run status first"
)
DECISION_FRESHNESS_CLASSIFICATION_PREFIXES = (
    "human_reward",
    "reward_overlay",
)
# Closed vocabularies for the values this module emits. Agent-facing
# projections validate caller-supplied input against them instead of copying
# arbitrary strings into a prompt.
DECISION_EVENT_KINDS = (
    "human_reward",
    "operator_gate",
    "operator_gate_resume_contract",
    "decision_classification",
)
DECISION_FRESHNESS_STATES = (
    "stale_rebase_required",
    "rebase_required",
    "fresh",
)

_DECISION_FRESHNESS_METHOD = "runtime.decision_freshness.project"
_DECISION_FRESHNESS_REQUEST_SCHEMA = "runtime_decision_freshness_request_v0"
_UTC_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)
_WARNING_ITEM_WIRE_FIELDS = (
    "goal_id",
    "requires_decision_point_rebase",
    "decision_kind",
    "freshness_state",
    "decision_at",
    "classification",
    "age_days",
    "newer_event_count_7d",
    "reason",
)

ParseTimestamp = Callable[[Any], Any]
DecisionKinds = Callable[[dict[str, Any]], list[str]]
EventClassForRun = Callable[[dict[str, Any]], str]
BlankEventClassCounts = Callable[[], dict[str, int]]


def _datetime_to_epoch_us(value: datetime) -> str:
    aware = value.astimezone(timezone.utc) if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    return str((aware - _UTC_EPOCH) // timedelta(microseconds=1))


def decision_event_kinds(
    run: dict[str, Any],
    *,
    decision_classifications: set[str],
    classification_prefixes: tuple[str, ...] = DECISION_FRESHNESS_CLASSIFICATION_PREFIXES,
) -> list[str]:
    human_reward, operator_gate, operator_gate_resume, decision_classification = (
        DECISION_EVENT_KINDS
    )
    kinds: list[str] = []
    if isinstance(run.get("human_reward"), dict):
        kinds.append(human_reward)
    if isinstance(run.get("operator_gate"), dict):
        kinds.append(operator_gate)
    if isinstance(run.get("operator_gate_resume_contract"), dict):
        kinds.append(operator_gate_resume)

    classification = str(run.get("classification") or "").lower()
    if not kinds and (
        classification in decision_classifications
        or classification.startswith(classification_prefixes)
    ):
        kinds.append(decision_classification)
    return kinds


def decision_freshness_reason(*, stale_by_age: bool, newer_event_count: int) -> str:
    response = effect_runtime_projection_result(
        _DECISION_FRESHNESS_METHOD,
        {
            "schema_version": _DECISION_FRESHNESS_REQUEST_SCHEMA,
            "operation": "decision_freshness_reason",
            "stale_by_age": stale_by_age,
            "newer_event_count": newer_event_count,
        },
    )
    reason = response.get("reason")
    if not isinstance(reason, str):
        raise RuntimeError(
            "runtime.decision_freshness.project(decision_freshness_reason) "
            "returned non-string reason"
        )
    return reason


def build_decision_freshness_summary(
    history: dict[str, Any],
    *,
    parse_timestamp: ParseTimestamp,
    decision_event_kinds: DecisionKinds,
    event_class_for_run: EventClassForRun,
    blank_event_class_counts: BlankEventClassCounts,
    window_days: int = DECISION_FRESHNESS_WINDOW_DAYS,
    item_limit: int = DECISION_FRESHNESS_ITEM_LIMIT,
    proxy_note: str = DECISION_FRESHNESS_PROXY_NOTE,
) -> dict[str, Any]:
    now = now_utc()
    cutoff = now - timedelta(days=window_days)
    runs = [run for run in history.get("runs") or [] if isinstance(run, dict)]

    indexed_runs: list[dict[str, Any]] = []
    for run in runs:
        generated_at = parse_timestamp(run.get("generated_at"))
        if generated_at is None:
            continue
        indexed_runs.append(
            {
                "goal_id": str(run.get("goal_id") or "unknown-goal"),
                "generated_at_iso": generated_at.isoformat(),
                "generated_at_epoch_us": _datetime_to_epoch_us(generated_at),
                "classification": run.get("classification"),
                "decision_kinds": list(decision_event_kinds(run)),
                "event_class": str(event_class_for_run(run)),
            }
        )

    response = effect_runtime_projection_result(
        _DECISION_FRESHNESS_METHOD,
        {
            "schema_version": _DECISION_FRESHNESS_REQUEST_SCHEMA,
            "operation": "build_summary",
            "indexed_runs": indexed_runs,
            "sample_run_count": len(runs),
            "now_iso": now.isoformat(),
            "now_epoch_us": _datetime_to_epoch_us(now),
            "cutoff_epoch_us": _datetime_to_epoch_us(cutoff),
            "blank_event_class_counts": dict(blank_event_class_counts()),
            "window_days": window_days,
            "item_limit": item_limit,
            "proxy_note": proxy_note,
        },
    )
    summary = response.get("summary")
    if not isinstance(summary, dict):
        raise RuntimeError(
            "runtime.decision_freshness.project(build_summary) returned non-object summary"
        )
    return summary


def decision_freshness_warning(
    status_payload: dict[str, Any],
    *,
    goal_id: str,
    item_limit: int = DECISION_FRESHNESS_WARNING_ITEM_LIMIT,
    message: str = DECISION_FRESHNESS_WARNING_MESSAGE,
) -> dict[str, Any] | None:
    freshness = (
        cast(dict[str, Any], status_payload.get("decision_freshness_summary"))
        if isinstance(status_payload.get("decision_freshness_summary"), dict)
        else None
    )
    if freshness is None:
        return None
    raw_items = freshness.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        return None

    wire_items = [
        {field: item.get(field) for field in _WARNING_ITEM_WIRE_FIELDS if field in item}
        for item in raw_items
        if isinstance(item, dict)
    ]
    if not wire_items:
        return None

    summary = freshness.get("summary")
    wire_summary: dict[str, Any] = {}
    if isinstance(summary, dict):
        for field in ("rebase_required_count", "stale_count"):
            if field in summary:
                wire_summary[field] = summary[field]

    wire_freshness: dict[str, Any] = {
        "items": wire_items,
        "summary": wire_summary,
    }
    if "source" in freshness:
        wire_freshness["source"] = freshness["source"]
    if "window_days" in freshness:
        wire_freshness["window_days"] = freshness["window_days"]

    response = effect_runtime_projection_result(
        _DECISION_FRESHNESS_METHOD,
        {
            "schema_version": _DECISION_FRESHNESS_REQUEST_SCHEMA,
            "operation": "build_warning",
            "freshness": wire_freshness,
            "goal_id": goal_id,
            "item_limit": item_limit,
            "message": message,
        },
    )
    warning = response.get("warning")
    if warning is None:
        return None
    if not isinstance(warning, dict):
        raise RuntimeError(
            "runtime.decision_freshness.project(build_warning) returned invalid warning"
        )
    return warning
