"""Thin adapter delegating external progress-review policy to TypeScript."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any, cast

from .. import effect_runtime as _ts_progress_review_runtime
from .progress_observation import progress_observation_from_run
from .progress_review_policy import (
    PROGRESS_REVIEW_PENDING_REASON as EXTERNAL_PROGRESS_REVIEW_PENDING_REASON,
    PROGRESS_REVIEW_SIGNALS as EXTERNAL_PROGRESS_REVIEW_SIGNALS,
)

EXTERNAL_PROGRESS_REVIEW_TRIGGER_KIND = "external_progress_review_drift"
EXTERNAL_PROGRESS_REVIEW_TRIGGER_SCHEMA_VERSION = "external_progress_review_trigger_v0"
EXTERNAL_PROGRESS_REVIEW_FRONTIER_PREFIX = "progress_review:"
EXTERNAL_PROGRESS_REVIEW_UNEVALUATED_REASONS: tuple[str, ...] = (
    "pending",
    "not_evaluated",
    "failed",
    "abstained",
    "stale",
    "undecided",
    "missing",
    "unattributed",
    "identity_conflict",
    "other_revision",
)

RunKey = tuple[str, str, str]
AckRecorded = Callable[[dict[str, Any]], bool]


def _plain_json(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, Mapping):
        return {str(key): _plain_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain_json(item) for item in value]
    return str(value)


def _prepare_runs(
    newest_first_runs: Iterable[dict[str, Any]],
    *,
    ack_recorded: AckRecorded,
) -> list[dict[str, Any]]:
    prepared: list[dict[str, Any]] = []
    for run in newest_first_runs:
        if not isinstance(run, dict):
            continue
        settlement = run.get("settlement_identity")
        prepared.append(
            {
                "generated_at": run.get("generated_at"),
                "agent_id": run.get("agent_id"),
                "todo_id": run.get("todo_id"),
                "classification": run.get("classification"),
                "turn_instance_id": run.get("turn_instance_id"),
                "settlement_identity": (
                    {"turn_instance_id": settlement.get("turn_instance_id")}
                    if isinstance(settlement, Mapping)
                    else None
                ),
                "ack_recorded": bool(ack_recorded(run)),
                "progress_observation": progress_observation_from_run(run),
            }
        )
    return prepared


def _prepare_receipts(
    receipts: Iterable[Mapping[str, Any]],
) -> tuple[list[Mapping[str, Any] | None], list[Any]]:
    originals: list[Mapping[str, Any] | None] = []
    encoded: list[Any] = []
    for item in receipts:
        if isinstance(item, Mapping):
            originals.append(item)
            encoded.append(_plain_json(item))
        else:
            originals.append(None)
            encoded.append(None)
    return originals, encoded


def index_progress_review_receipts(
    receipts: Iterable[Mapping[str, Any]],
) -> tuple[dict[str, Mapping[str, Any] | None], dict[RunKey, Mapping[str, Any] | None]]:
    """Index receipts by Turn or exact (generated_at, agent_id, todo_id) fallback."""

    originals, encoded = _prepare_receipts(receipts)
    result = _ts_progress_review_runtime.effect_runtime_result(
        "work_item.external_progress_review.evaluate",
        {"action": "index_receipts", "receipts": encoded},
    )
    by_turn_raw = cast(Mapping[str, int | None], result.get("by_turn_indices", {}))
    by_turn: dict[str, Mapping[str, Any] | None] = {
        turn: None if idx is None else originals[idx]
        for turn, idx in by_turn_raw.items()
    }
    by_key: dict[RunKey, Mapping[str, Any] | None] = {}
    for entry in cast(list[Mapping[str, Any]], result.get("by_key_entries", [])):
        key_items = cast(list[str], entry["key"])
        raw_idx = entry.get("index")
        key: RunKey = (key_items[0], key_items[1], key_items[2])
        by_key[key] = None if raw_idx is None else originals[cast(int, raw_idx)]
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

    _, encoded_receipts = _prepare_receipts(receipts)
    result = _ts_progress_review_runtime.effect_runtime_result(
        "work_item.external_progress_review.evaluate",
        {
            "action": "evaluate_trigger",
            "runs": _prepare_runs(newest_first_runs, ack_recorded=ack_recorded),
            "receipts": encoded_receipts,
            "agent_id": agent_id,
            "threshold": threshold,
            "signal": signal,
            "contract_revision": contract_revision,
            "neutral_classifications": [str(item) for item in neutral_classifications],
        },
    )
    trigger = result.get("trigger")
    return cast(dict[str, Any], trigger) if isinstance(trigger, dict) else None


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
    _, encoded_receipts = _prepare_receipts(
        raw_receipts if isinstance(raw_receipts, list) else []
    )
    result = _ts_progress_review_runtime.effect_runtime_result(
        "work_item.external_progress_review.evaluate",
        {
            "action": "evaluate_trigger",
            "runs": _prepare_runs(newest_first_runs, ack_recorded=ack_recorded),
            "receipts": encoded_receipts,
            "agent_id": agent_id,
            "policy": _plain_json(policy),
            "neutral_classifications": [str(item) for item in neutral_classifications],
        },
    )
    trigger = result.get("trigger")
    if not isinstance(trigger, dict) or not trigger:
        return None
    return build_obligation([trigger], agent_todos=agent_todos)


__all__ = [
    "EXTERNAL_PROGRESS_REVIEW_FRONTIER_PREFIX",
    "EXTERNAL_PROGRESS_REVIEW_PENDING_REASON",
    "EXTERNAL_PROGRESS_REVIEW_SIGNALS",
    "EXTERNAL_PROGRESS_REVIEW_TRIGGER_KIND",
    "EXTERNAL_PROGRESS_REVIEW_TRIGGER_SCHEMA_VERSION",
    "EXTERNAL_PROGRESS_REVIEW_UNEVALUATED_REASONS",
    "external_progress_review_obligation",
    "external_progress_review_trigger",
    "index_progress_review_receipts",
]
