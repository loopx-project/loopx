from __future__ import annotations

import json
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Optional, cast

from ..effect_runtime import effect_runtime_result

WORK_ITEM_LIFECYCLE_METHOD = "work_item.lifecycle.evaluate"
WORK_ITEM_LIFECYCLE_REQUEST_SCHEMA = "work_item_lifecycle_policy_request_v0"
WORK_ITEM_LIFECYCLE_RESULT_SCHEMA = "work_item_lifecycle_policy_result_v0"
_MAX_LIFECYCLE_BATCH_ITEMS = 512

CompactProjection = Callable[[Any], Optional[dict[str, Any]]]


def _wire_value(value: Any) -> Any:
    if isinstance(value, Enum):
        return _wire_value(value.value)
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, Mapping):
        return {str(key): _wire_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [_wire_value(item) for item in value]
    return value


_history_cache: ContextVar[dict[tuple[str, str], Any] | None] = ContextVar(
    "lifecycle_history_cache", default=None
)
_pending_batch_runs: ContextVar[list[dict[str, Any]] | None] = ContextVar(
    "lifecycle_pending_batch_runs", default=None
)


@contextmanager
def lifecycle_history_scope(
    runs: Iterable[Mapping[str, Any]] | None = None,
) -> Iterator[None]:
    """Share identical pure policy reads only while formatting one history."""
    cache: dict[tuple[str, str], Any] = {}
    queued = [dict(run) for run in runs if isinstance(run, Mapping)] if runs is not None else None
    cache_token = _history_cache.set(cache)
    runs_token = _pending_batch_runs.set(queued)
    try:
        yield
    finally:
        _pending_batch_runs.reset(runs_token)
        _history_cache.reset(cache_token)
        cache.clear()


def _prefetch_pending_run_flags(
    lifecycle_priority: tuple[str, ...],
    cache: dict[tuple[str, str], Any],
) -> None:
    queued = _pending_batch_runs.get()
    if not queued:
        return
    _pending_batch_runs.set(None)
    priority_list = list(lifecycle_priority)
    pending: list[tuple[str, dict[str, Any]]] = []
    seen_keys: set[str] = set()
    for run in queued:
        if (
            run.get("human_reward") is not None
            or run.get("operator_gate") is not None
            or run.get("controller_readiness") is not None
        ):
            continue
        wire_item = {
            "run": {
                "classification": _wire_value(run.get("classification")),
                "project_map": {} if isinstance(run.get("project_map"), Mapping) else None,
            },
            "human_reward": None,
            "operator_gate": None,
            "controller_readiness": None,
        }
        payload = {"lifecycle_priority": priority_list, **wire_item}
        key = json.dumps(payload, separators=(",", ":"))
        if len(key) > 4096 or key in seen_keys or ("run_flags", key) in cache:
            continue
        seen_keys.add(key)
        pending.append((key, wire_item))
    if len(pending) < 2:
        return
    for start in range(0, len(pending), _MAX_LIFECYCLE_BATCH_ITEMS):
        chunk = pending[start : start + _MAX_LIFECYCLE_BATCH_ITEMS]
        results = _call_policy(
            "run_flags",
            {
                "lifecycle_priority": priority_list,
                "items": [item for _, item in chunk],
            },
        )
        if not isinstance(results, list) or len(results) != len(chunk):
            raise RuntimeError("TypeScript work_item.lifecycle.evaluate returned an invalid batch response")
        for (key, _), flags in zip(chunk, results, strict=True):
            cache[("run_flags", key)] = list(flags) if isinstance(flags, list) else []


def _history_policy(operation: str, payload: dict[str, Any]) -> Any:
    cache = _history_cache.get()
    if cache is None:
        return _call_policy(operation, payload)
    key = json.dumps(payload, separators=(",", ":"))
    if len(key) > 4096:
        return _call_policy(operation, payload)
    cache_key = (operation, key)
    if cache_key in cache:
        result = cache[cache_key]
    else:
        result = _call_policy(operation, payload)
        if len(cache) < 512:
            cache[cache_key] = result
    return list(result) if isinstance(result, list) else result


def _call_policy(operation: str, payload: dict[str, Any]) -> Any:
    response = effect_runtime_result(
        WORK_ITEM_LIFECYCLE_METHOD,
        {
            "schema_version": WORK_ITEM_LIFECYCLE_REQUEST_SCHEMA,
            "operation": operation,
            **payload,
        },
    )
    if (
        not isinstance(response, Mapping)
        or response.get("schema_version") != WORK_ITEM_LIFECYCLE_RESULT_SCHEMA
    ):
        raise RuntimeError(
            "TypeScript work_item.lifecycle.evaluate returned an invalid response"
        )
    return response.get("result")


def ordered_lifecycle_flags(
    flags: list[str],
    *,
    lifecycle_priority: tuple[str, ...],
) -> list[str]:
    if not flags:
        return []
    return cast(
        list[str],
        _call_policy(
            "ordered_flags",
            {"flags": list(flags), "lifecycle_priority": list(lifecycle_priority)},
        ),
    )


def primary_lifecycle_phase(
    flags: list[str],
    *,
    lifecycle_priority: tuple[str, ...],
    fallback: str = "registered",
) -> str:
    if not flags:
        return fallback
    return cast(
        str,
        _history_policy(
            "primary_phase",
            {
                "flags": list(flags),
                "lifecycle_priority": list(lifecycle_priority),
                "fallback": fallback,
            },
        ),
    )


def _run_inputs(
    run: dict[str, Any] | None,
    compact_human_reward: CompactProjection,
    compact_operator_gate: CompactProjection,
    compact_controller_readiness: CompactProjection,
    *,
    run_key: str = "run",
) -> dict[str, Any]:
    if run is None:
        return {}
    # The TS policy inspects project_map's record shape, never its contents.
    return {
        run_key: {
            "classification": _wire_value(run.get("classification")),
            "project_map": {} if isinstance(run.get("project_map"), Mapping) else None,
        },
        "human_reward": _wire_value(compact_human_reward(run.get("human_reward"))),
        "operator_gate": _wire_value(compact_operator_gate(run.get("operator_gate"))),
        "controller_readiness": _wire_value(
            compact_controller_readiness(run.get("controller_readiness"))
        ),
    }


def run_lifecycle_flags(
    run: dict[str, Any] | None,
    *,
    lifecycle_priority: tuple[str, ...],
    compact_human_reward: CompactProjection,
    compact_operator_gate: CompactProjection,
    compact_controller_readiness: CompactProjection,
) -> list[str]:
    if not isinstance(run, dict):
        return []
    cache = _history_cache.get()
    if cache is not None and _pending_batch_runs.get():
        _prefetch_pending_run_flags(lifecycle_priority, cache)
    return cast(
        list[str],
        _history_policy(
            "run_flags",
            {
                "lifecycle_priority": list(lifecycle_priority),
                **_run_inputs(
                    run, compact_human_reward, compact_operator_gate, compact_controller_readiness,
                ),
            },
        ),
    )


def run_lifecycle_phase(
    run: dict[str, Any] | None,
    *,
    lifecycle_priority: tuple[str, ...],
    compact_human_reward: CompactProjection,
    compact_operator_gate: CompactProjection,
    compact_controller_readiness: CompactProjection,
) -> str:
    if not isinstance(run, dict):
        return "run_recorded"
    return cast(
        str,
        _call_policy(
            "run_phase",
            {
                "lifecycle_priority": list(lifecycle_priority),
                **_run_inputs(
                    run, compact_human_reward, compact_operator_gate, compact_controller_readiness,
                ),
            },
        ),
    )


def goal_lifecycle_fields(
    goal: dict[str, Any],
    current_run: dict[str, Any] | None,
    *,
    lifecycle_priority: tuple[str, ...],
    connected_adapter_statuses: set[str],
    compact_human_reward: CompactProjection,
    compact_operator_gate: CompactProjection,
    compact_controller_readiness: CompactProjection,
) -> dict[str, Any]:
    return cast(
        dict[str, Any],
        _call_policy(
            "goal_fields",
            {
                "goal": _wire_value({key: goal.get(key) for key in ("adapter_status", "status")}),
                "lifecycle_priority": list(lifecycle_priority),
                "connected_adapter_statuses": sorted(connected_adapter_statuses),
                **_run_inputs(
                    current_run if isinstance(current_run, dict) and current_run else None,
                    compact_human_reward,
                    compact_operator_gate,
                    compact_controller_readiness,
                    run_key="current_run",
                ),
            },
        ),
    )
