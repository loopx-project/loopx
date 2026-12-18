"""Control-plane Python bridge for Goal-level Managed Operator stride policy."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..effect_runtime import EffectRuntimeRejected, effect_runtime_result


def resolve_goal_managed_stride_override(goal: Mapping[str, Any]) -> tuple[bool, int | None, bool | None]:
    """Inspect explicit Goal-level `policy.managed_operators` stride configuration.

    Returns `(has_explicit_managed_operators, replan_cadence_count_or_none_when_off, yardstick_or_none)`.
    Untouched Goals without `policy.managed_operators` return `(False, None, None)` so
    existing default cadence behavior stays byte-for-byte unchanged.
    """
    raw_policy = goal.get("policy")
    policy = {str(k): v for k, v in raw_policy.items()} if isinstance(raw_policy, Mapping) else {}
    raw_managed = policy.get("managed_operators")
    if not isinstance(raw_managed, Mapping):
        return False, None, None
    try:
        resolved = effect_runtime_result(
            "turn_driver.managed_operators.resolve",
            {"goal_policy": policy},
        )
    except EffectRuntimeRejected:
        return False, None, None
    if not isinstance(resolved, Mapping):
        return False, None, None
    ops = resolved.get("metaDecisionOperators")
    ops_map = ops if isinstance(ops, Mapping) else {}
    stride_params = resolved.get("strideParameters")
    stride_map = stride_params if isinstance(stride_params, Mapping) else {}
    if ops_map.get("stride") is not True:
        return True, None, False
    count = stride_map.get("replanCadenceCount")
    cadence = int(count) if isinstance(count, int) and not isinstance(count, bool) and count >= 1 else 6
    yardstick = True if stride_map.get("yardstickEnabled") is True else None
    return True, cadence, yardstick
