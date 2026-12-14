"""Python facade for TypeScript-owned external progress-review trigger policy."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any

from ..effect_runtime import effect_runtime_result
from .progress_observation import progress_observation_from_run
from .progress_review_policy import (
    PROGRESS_REVIEW_PENDING_REASON as EXTERNAL_PROGRESS_REVIEW_PENDING_REASON,
    PROGRESS_REVIEW_SIGNALS as EXTERNAL_PROGRESS_REVIEW_SIGNALS,
)

EXTERNAL_PROGRESS_REVIEW_TRIGGER_KIND = "external_progress_review_drift"
EXTERNAL_PROGRESS_REVIEW_TRIGGER_SCHEMA_VERSION = "external_progress_review_trigger_v0"
EXTERNAL_PROGRESS_REVIEW_FRONTIER_PREFIX = "progress_review:"
EXTERNAL_PROGRESS_REVIEW_UNEVALUATED_REASONS: tuple[str, ...] = (
    "pending", "not_evaluated", "failed", "abstained", "stale",
    "undecided", "missing", "unattributed", "identity_conflict", "other_revision",
)
RunKey = tuple[str, str, str]
AckRecorded = Callable[[dict[str, Any]], bool]


def _plain(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {str(k): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


def index_progress_review_receipts(
    receipts: Iterable[Mapping[str, Any]],
) -> tuple[dict[str, Mapping[str, Any] | None], dict[RunKey, Mapping[str, Any] | None]]:
    """Index receipts by Turn or exact (generated_at, agent_id, todo_id) fallback."""
    result = effect_runtime_result(
        "work_item.external_progress_review.evaluate",
        {"operation": "index_receipts", "receipts": [_plain(r) for r in receipts]},
        large_local_snapshot=True,
    )
    by_turn: dict[str, Mapping[str, Any] | None] = dict(result["by_turn"])
    by_key: dict[RunKey, Mapping[str, Any] | None] = {
        (str(e["key"][0]), str(e["key"][1]), str(e["key"][2])): e["receipt"] for e in result["by_key_entries"]
    }
    return by_turn, by_key


def external_progress_review_trigger(
    newest_first_runs: Iterable[dict[str, Any]],
    *,
    receipts: Iterable[Mapping[str, Any]],
    agent_id: str | None,
    threshold: int,
    signal: str,
    contract_revision: str | None,
    ack_recorded: AckRecorded,
    neutral_classifications: Iterable[str] = (),
) -> dict[str, Any] | None:
    """Return a trigger when a drift streak formed and was not discharged."""
    pinned = str(contract_revision or "").strip()
    if signal not in EXTERNAL_PROGRESS_REVIEW_SIGNALS or not pinned:
        return None
    runs = [run for run in newest_first_runs if isinstance(run, dict)]
    result = effect_runtime_result(
        "work_item.external_progress_review.evaluate",
        {
            "operation": "trigger",
            "newest_first_runs": [_plain(run) for run in runs],
            "receipts": [_plain(r) for r in receipts],
            "agent_id": agent_id,
            "threshold": int(threshold),
            "signal": signal,
            "contract_revision": pinned,
            "ack_recorded_flags": [bool(ack_recorded(run)) for run in runs],
            "progress_observations": [progress_observation_from_run(run) for run in runs],
            "neutral_classifications": [str(item) for item in neutral_classifications],
            "allowed_signals": list(EXTERNAL_PROGRESS_REVIEW_SIGNALS),
            "pending_reason": EXTERNAL_PROGRESS_REVIEW_PENDING_REASON,
        },
        large_local_snapshot=True,
    )
    trigger = result.get("trigger") if isinstance(result, Mapping) else None
    return dict(trigger) if isinstance(trigger, Mapping) else None


def external_progress_review_obligation(
    newest_first_runs: list[dict[str, Any]],
    *,
    external_progress_review: Mapping[str, Any] | None,
    agent_id: str | None,
    ack_recorded: AckRecorded,
    build_obligation: Callable[..., dict[str, Any] | None],
    agent_todos: dict[str, Any] | None,
    neutral_classifications: Iterable[str] = (),
) -> dict[str, Any] | None:
    """Raise the existing obligation from receipts only under an `assist` policy."""
    if not isinstance(external_progress_review, Mapping):
        return None
    policy = external_progress_review.get("policy")
    if not isinstance(policy, Mapping) or policy.get("mode") != "assist":
        return None
    raw_receipts = external_progress_review.get("receipts")
    trigger = external_progress_review_trigger(
        newest_first_runs,
        receipts=raw_receipts if isinstance(raw_receipts, list) else [],
        agent_id=agent_id,
        threshold=int(policy.get("drift_threshold") or 2),
        signal=str(policy.get("signal") or "noul"),
        contract_revision=str(policy["contract_revision"]) if policy.get("contract_revision") else None,
        ack_recorded=ack_recorded,
        neutral_classifications=neutral_classifications,
    )
    return build_obligation([trigger], agent_todos=agent_todos) if trigger else None


__all__ = [
    "EXTERNAL_PROGRESS_REVIEW_FRONTIER_PREFIX", "EXTERNAL_PROGRESS_REVIEW_PENDING_REASON",
    "EXTERNAL_PROGRESS_REVIEW_SIGNALS", "EXTERNAL_PROGRESS_REVIEW_TRIGGER_KIND",
    "EXTERNAL_PROGRESS_REVIEW_TRIGGER_SCHEMA_VERSION", "EXTERNAL_PROGRESS_REVIEW_UNEVALUATED_REASONS",
    "external_progress_review_obligation", "external_progress_review_trigger", "index_progress_review_receipts",
]
