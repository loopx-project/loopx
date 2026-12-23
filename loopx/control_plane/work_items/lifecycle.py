from __future__ import annotations

from collections.abc import Mapping
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Optional, cast

from ..effect_runtime import effect_runtime_result

WORK_ITEM_LIFECYCLE_METHOD = "work_item.lifecycle.evaluate"
WORK_ITEM_LIFECYCLE_REQUEST_SCHEMA = "work_item_lifecycle_policy_request_v0"
WORK_ITEM_LIFECYCLE_RESULT_SCHEMA = "work_item_lifecycle_policy_result_v0"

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
        _call_policy(
            "primary_phase",
            {
                "flags": list(flags),
                "lifecycle_priority": list(lifecycle_priority),
                "fallback": fallback,
            },
        ),
    )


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
    return cast(
        list[str],
        _call_policy(
            "run_flags",
            {
                "run": _wire_value(run),
                "lifecycle_priority": list(lifecycle_priority),
                "human_reward": _wire_value(compact_human_reward(run.get("human_reward"))),
                "operator_gate": _wire_value(compact_operator_gate(run.get("operator_gate"))),
                "controller_readiness": _wire_value(
                    compact_controller_readiness(run.get("controller_readiness"))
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
                "run": _wire_value(run),
                "lifecycle_priority": list(lifecycle_priority),
                "human_reward": _wire_value(compact_human_reward(run.get("human_reward"))),
                "operator_gate": _wire_value(compact_operator_gate(run.get("operator_gate"))),
                "controller_readiness": _wire_value(
                    compact_controller_readiness(run.get("controller_readiness"))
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
    run_payload = _wire_value(current_run) if isinstance(current_run, dict) and current_run else None
    human_reward = (
        _wire_value(compact_human_reward(current_run.get("human_reward")))
        if isinstance(current_run, dict) and current_run
        else None
    )
    operator_gate = (
        _wire_value(compact_operator_gate(current_run.get("operator_gate")))
        if isinstance(current_run, dict) and current_run
        else None
    )
    controller_readiness = (
        _wire_value(compact_controller_readiness(current_run.get("controller_readiness")))
        if isinstance(current_run, dict) and current_run
        else None
    )
    return cast(
        dict[str, Any],
        _call_policy(
            "goal_fields",
            {
                "goal": _wire_value(goal),
                "current_run": run_payload,
                "lifecycle_priority": list(lifecycle_priority),
                "connected_adapter_statuses": sorted(connected_adapter_statuses),
                "human_reward": human_reward,
                "operator_gate": operator_gate,
                "controller_readiness": controller_readiness,
            },
        ),
    )
