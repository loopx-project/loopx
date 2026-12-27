"""Control-plane Python bridge for Goal-level and Session-scoped Managed Operator stride policy."""
from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from ..effect_runtime import EffectRuntimeRejected, effect_runtime_result


@dataclass(frozen=True)
class _ScopedSessionStride:
    goal_id: str
    agent_id: str | None
    stride: Mapping[str, Any]


_ACTIVE_SESSION_STRIDE: ContextVar[_ScopedSessionStride | None] = ContextVar(
    "loopx_managed_session_stride_override",
    default=None,
)


@contextmanager
def managed_session_stride_scope(
    *,
    goal_id: str,
    agent_id: str | None = None,
    stride: Mapping[str, Any] | None = None,
) -> Iterator[None]:
    """Bind a managed session's effective stride strictly for its own in-process turn checks."""
    if not isinstance(stride, Mapping) or stride.get("explicit") is not True or not goal_id:
        yield
        return
    token = _ACTIVE_SESSION_STRIDE.set(
        _ScopedSessionStride(
            goal_id=str(goal_id),
            agent_id=str(agent_id) if agent_id else None,
            stride=dict(stride),
        )
    )
    try:
        yield
    finally:
        _ACTIVE_SESSION_STRIDE.reset(token)


def _resolve_session_stride_mapping(
    session_stride: Mapping[str, Any],
) -> tuple[bool, int | None, bool | None]:
    if session_stride.get("explicit") is not True:
        return False, None, None
    if session_stride.get("active") is not True:
        return True, None, False
    count = session_stride.get("replan_cadence_count")
    if count is None:
        count = session_stride.get("replanCadenceCount")
    cadence = int(count) if isinstance(count, int) and not isinstance(count, bool) and count >= 1 else 6
    raw_yardstick = session_stride.get("yardstick_enabled")
    if raw_yardstick is None:
        raw_yardstick = session_stride.get("yardstickEnabled")
    yardstick = True if raw_yardstick is True else None
    return True, cadence, yardstick


def active_managed_session_stride_agent_id(goal_id: str) -> str | None:
    """Return the bound agent_id if an explicit session stride scope is active for `goal_id`."""
    scoped = _ACTIVE_SESSION_STRIDE.get()
    if scoped is not None and goal_id and scoped.goal_id == goal_id:
        return scoped.agent_id
    return None


def resolve_goal_managed_stride_override(
    goal: Mapping[str, Any],
    *,
    session_stride: Mapping[str, Any] | None = None,
    agent_id: str | None = None,
    allow_scoped_session: bool = True,
) -> tuple[bool, int | None, bool | None]:
    """Inspect explicit session-scoped or Goal-level `policy.managed_operators` stride configuration.

    Returns `(has_explicit_managed_operators, replan_cadence_count_or_none_when_off, yardstick_or_none)`.
    Caller-owned Goal `execution_profile` overrides still take precedence before calling this helper.
    Untouched Goals without `policy.managed_operators` or a session stride return `(False, None, None)`
    so existing default cadence behavior stays byte-for-byte unchanged.
    """
    if isinstance(session_stride, Mapping):
        resolved_session = _resolve_session_stride_mapping(session_stride)
        if resolved_session[0]:
            return resolved_session
    if allow_scoped_session:
        scoped = _ACTIVE_SESSION_STRIDE.get()
        goal_id = str(goal.get("id") or "")
        if (
            scoped is not None
            and goal_id
            and scoped.goal_id == goal_id
            and (scoped.agent_id is None or agent_id is None or str(agent_id) == scoped.agent_id)
        ):
            resolved_scoped = _resolve_session_stride_mapping(scoped.stride)
            if resolved_scoped[0]:
                return resolved_scoped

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
