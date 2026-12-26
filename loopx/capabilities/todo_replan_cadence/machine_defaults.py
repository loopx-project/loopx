from __future__ import annotations

from collections.abc import Mapping
from ...control_plane.runtime.json_clone import clone_json_mapping
from typing import Any
from enum import Enum
from pathlib import Path

from ...control_plane.goals.goal_vision_policy import (
    DEFAULT_EFFECTIVE_TURN_REPLAN_THRESHOLD,
    DEFAULT_PLANNING_HORIZON_GOAL,
    normalize_completed_todo_replan_threshold,
    normalize_effective_turn_replan_threshold,
)
from ...control_plane.work_items.stride_policy_codec import (
    LIVE_STRIDE_STRATEGY,
    normalize_stride_strategy,
    stride_strategy_options,
)
from ..machine_configuration.contract import (
    MACHINE_CONFIGURATION_SCHEMA,
    MachineConfigurationNamespace,
)

TODO_REPLAN_CADENCE_MACHINE_DEFAULTS_SCHEMA = "todo_replan_cadence_machine_defaults_v0"


# Extends the existing cadence capability configuration (machine schema v1).
# The work-item TS owner decides which history and receipts count.
class ReplanCadenceUnit(str, Enum):
    COMPLETED_TODOS = "completed_todos"
    EFFECTIVE_TURNS = "effective_turns"


TODO_REPLAN_CADENCE_MACHINE_DEFAULTS_V1 = "todo_replan_cadence_machine_defaults_v1"
TODO_REPLAN_CADENCE_MACHINE_DEFAULTS_V2 = "todo_replan_cadence_machine_defaults_v2"

# Older runtimes require this field in device v2 files. The live configuration
# and public editor omit it.
LEGACY_STRIDE_STRATEGY_KEY = "stride_strategy"


def reject_removed_stride_strategy(update: Mapping[str, Any]) -> None:
    """Writes no longer accept the removed switch; legacy reads still decode."""

    if LEGACY_STRIDE_STRATEGY_KEY in update:
        raise ValueError(
            "stride_strategy was removed: evidence_conditioned_v1 stride is always on "
            "and cannot be configured"
        )


def _apply_public_update(current: Any, update: Mapping[str, Any]) -> dict[str, Any]:
    reject_removed_stride_strategy(update)
    desired = dict(update)
    if desired.get("schema_version") == TODO_REPLAN_CADENCE_MACHINE_DEFAULTS_V2 and isinstance(current, Mapping):
        stored = current.get(LEGACY_STRIDE_STRATEGY_KEY)
        if stored in stride_strategy_options():
            desired[LEGACY_STRIDE_STRATEGY_KEY] = stored
    return desired


def normalize_replan_cadence_configuration(raw: Mapping[str, Any]) -> dict[str, Any]:
    if set(raw) == {"completed_todos"}:
        return {
            "count_unit": ReplanCadenceUnit.COMPLETED_TODOS.value,
            "count": normalize_completed_todo_replan_threshold(raw["completed_todos"]),
        }
    if not {"count_unit", "count"} <= set(raw) or set(raw) - {"count_unit", "count", LEGACY_STRIDE_STRATEGY_KEY, "planning_horizon_goal", "yardstick_enabled"}:
        raise ValueError("review cadence requires count_unit and count")
    try:
        unit = ReplanCadenceUnit(raw["count_unit"])
    except (ValueError, TypeError):
        raise ValueError(
            "count_unit must be completed_todos or effective_turns"
        ) from None
    count = raw["count"]
    if unit is ReplanCadenceUnit.COMPLETED_TODOS:
        count = normalize_completed_todo_replan_threshold(count)
    else:
        count = normalize_effective_turn_replan_threshold(count)
    result = {"count_unit": unit.value, "count": count}
    if LEGACY_STRIDE_STRATEGY_KEY in raw:
        normalize_stride_strategy(raw[LEGACY_STRIDE_STRATEGY_KEY])
    if "planning_horizon_goal" in raw:
        if not isinstance(raw["planning_horizon_goal"], bool):
            raise ValueError("planning_horizon_goal must be a boolean")
        result["planning_horizon_goal"] = raw["planning_horizon_goal"]
    if "yardstick_enabled" in raw:
        if not isinstance(raw["yardstick_enabled"], bool):
            raise ValueError("yardstick_enabled must be a boolean")
        result["yardstick_enabled"] = raw["yardstick_enabled"]
    return result


def normalize_todo_replan_cadence_machine_defaults(
    raw: Mapping[str, Any],
) -> dict[str, Any]:
    version = raw.get("schema_version")
    if version == TODO_REPLAN_CADENCE_MACHINE_DEFAULTS_SCHEMA:
        if set(raw) - {"schema_version", "completed_todos"}:
            raise ValueError("todo_replan_cadence contains unsupported fields")
        return {
            "schema_version": version,
            "completed_todos": normalize_completed_todo_replan_threshold(
                raw.get("completed_todos")
            ),
        }
    if version not in (TODO_REPLAN_CADENCE_MACHINE_DEFAULTS_V1, TODO_REPLAN_CADENCE_MACHINE_DEFAULTS_V2):
        raise ValueError("todo_replan_cadence must use a supported v0, v1 or v2 schema")
    expected = {"schema_version", "count_unit", "count"}
    if version == TODO_REPLAN_CADENCE_MACHINE_DEFAULTS_V2:
        if LEGACY_STRIDE_STRATEGY_KEY in raw:
            expected.add(LEGACY_STRIDE_STRATEGY_KEY)
        if "planning_horizon_goal" in raw:
            expected.add("planning_horizon_goal")
        if "yardstick_enabled" in raw:
            expected.add("yardstick_enabled")
    if set(raw) != expected:
        raise ValueError("review configuration fields do not match its schema version")
    normalized = {
        "schema_version": version,
        **normalize_replan_cadence_configuration(
            {key: value for key, value in raw.items() if key != "schema_version"}
        ),
    }
    if version == TODO_REPLAN_CADENCE_MACHINE_DEFAULTS_V2:
        normalized[LEGACY_STRIDE_STRATEGY_KEY] = raw.get(LEGACY_STRIDE_STRATEGY_KEY, LIVE_STRIDE_STRATEGY)
    return normalized


def cadence_configuration_value(raw: Mapping[str, Any]) -> dict[str, Any]:
    normalized = normalize_todo_replan_cadence_machine_defaults(raw)
    return normalize_replan_cadence_configuration(
        {key: value for key, value in normalized.items() if key != "schema_version"}
    )


def default_replan_cadence_configuration() -> dict[str, Any]:
    """One capability default for configuration editors and runtime inheritance."""
    return {
        "count_unit": ReplanCadenceUnit.EFFECTIVE_TURNS.value,
        "count": DEFAULT_EFFECTIVE_TURN_REPLAN_THRESHOLD,
        "planning_horizon_goal": DEFAULT_PLANNING_HORIZON_GOAL,
        "yardstick_enabled": False,
    }


def todo_replan_cadence_machine_configuration_namespace() -> (
    MachineConfigurationNamespace
):
    return MachineConfigurationNamespace(
        namespace="todo_replan_cadence",
        schema_versions=frozenset(
            {
                TODO_REPLAN_CADENCE_MACHINE_DEFAULTS_SCHEMA,
                TODO_REPLAN_CADENCE_MACHINE_DEFAULTS_V1,
                TODO_REPLAN_CADENCE_MACHINE_DEFAULTS_V2,
            }
        ),
        normalize=normalize_todo_replan_cadence_machine_defaults,
        project_public=lambda value: {key: item for key, item in value.items() if key != LEGACY_STRIDE_STRATEGY_KEY},
        apply_public_update=_apply_public_update,
        title="Goal review and stride",
        description=(
            "Live review threshold for Goals without an explicit cadence override. "
            "Defaults to six settled work Turns; completed Todos remain an explicit option. "
            "Evidence-conditioned stride is always on; fresh Vision reviews require a bounded structured work-shape proposal. "
            "It does not create "
            "turns, spend quota, or grant authority."
        ),
        default_configuration={
            "schema_version": TODO_REPLAN_CADENCE_MACHINE_DEFAULTS_V2,
            **default_replan_cadence_configuration(),
        },
    )


def _machine_default(
    machine_configuration: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    if machine_configuration is None:
        return None
    if machine_configuration.get("schema_version") != MACHINE_CONFIGURATION_SCHEMA:
        raise ValueError(
            f"machine_configuration must use {MACHINE_CONFIGURATION_SCHEMA}"
        )
    namespaces = machine_configuration.get("namespaces")
    if not isinstance(namespaces, Mapping):
        raise TypeError("machine_configuration.namespaces must be an object")
    raw = namespaces.get("todo_replan_cadence")
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise TypeError(
            "machine_configuration.namespaces.todo_replan_cadence must be an object"
        )
    return cadence_configuration_value(raw)


def raw_profile_keys(raw_profile: Any) -> set[str]:
    return {str(k) for k in raw_profile} if isinstance(raw_profile, Mapping) else set()


def apply_todo_replan_cadence_machine_default(
    goal: Mapping[str, Any],
    machine_configuration: Mapping[str, Any] | None,
    *,
    session_stride: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Project the live machine default without overwriting a Goal override."""

    projected = clone_json_mapping(goal)
    raw_profile = goal.get("execution_profile")
    cadence = _machine_default(machine_configuration)
    if cadence is None:
        cadence = default_replan_cadence_configuration()
    profile = dict(raw_profile) if isinstance(raw_profile, Mapping) else {}
    profile.pop(LEGACY_STRIDE_STRATEGY_KEY, None)
    # Yardstick is independent of the cadence override. Keep
    # absence sparse and default-off; explicit false always wins inheritance.
    if "yardstick_enabled" not in profile and cadence.get("yardstick_enabled") is True:
        profile["yardstick_enabled"] = True
    if "replan_after_completed_todos" in profile or "replan_after_effective_turns" in profile:
        if profile != raw_profile:
            projected["execution_profile"] = profile
        return projected
    from ..managed_operator_config import resolve_goal_managed_stride_override

    has_managed_stride, managed_cadence, managed_yardstick = resolve_goal_managed_stride_override(
        goal,
        session_stride=session_stride,
    )
    if has_managed_stride:
        if managed_cadence is not None:
            profile["replan_after_effective_turns"] = managed_cadence
        if "yardstick_enabled" not in raw_profile_keys(raw_profile) and managed_yardstick is not None:
            if managed_yardstick is True:
                profile["yardstick_enabled"] = True
            else:
                profile.pop("yardstick_enabled", None)
        if profile:
            projected["execution_profile"] = profile
        return projected
    field = (
        "replan_after_effective_turns"
        if cadence["count_unit"] == ReplanCadenceUnit.EFFECTIVE_TURNS.value
        else "replan_after_completed_todos"
    )
    profile[field] = cadence["count"]
    if "planning_horizon_goal" not in profile and "planning_horizon_goal" in cadence:
        profile["planning_horizon_goal"] = cadence["planning_horizon_goal"]
    projected["execution_profile"] = profile
    return projected


def resolve_todo_replan_cadence_goal(
    goal: Mapping[str, Any],
    runtime_root: Path | None,
    *,
    session_stride: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Resolve live cadence for raw-registry writeback callers, without writes.

    History already composes machine defaults before calling the history codec.
    Explicit cadence and Yardstick overrides remain independent. A cadence-only
    Goal still reads the live device Yardstick preference; explicit choices
    for both can skip device configuration IO.
    """
    profile = goal.get("execution_profile")
    if isinstance(profile, Mapping) and "yardstick_enabled" in profile and (
        "replan_after_effective_turns" in profile
        or "replan_after_completed_todos" in profile
    ):
        return apply_todo_replan_cadence_machine_default(
            goal, None, session_stride=session_stride
        )
    from ..machine_configuration.builtins import build_builtin_machine_configuration_registry
    from ..machine_configuration.store import read_machine_configuration

    machine = (
        read_machine_configuration(
            runtime_root, registry=build_builtin_machine_configuration_registry(),
            namespace_ids=("todo_replan_cadence",),
        ) if runtime_root is not None else None
    )
    return apply_todo_replan_cadence_machine_default(
        goal, machine, session_stride=session_stride
    )


def work_yardstick_enabled(goal: dict[str, Any], runtime_root: Path | None) -> bool:
    """Independent opt-in resolved through the existing review configuration."""
    resolved = resolve_todo_replan_cadence_goal(goal, runtime_root)
    return (resolved.get("execution_profile") or {}).get("yardstick_enabled") is True
