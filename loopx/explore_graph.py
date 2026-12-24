"""Compatibility adapters for the typed Explore Harness mode owner."""

from __future__ import annotations

from typing import Any, cast

from collections.abc import Mapping
from functools import lru_cache

_LAZY_EFFECT_RUNTIME_EXPORTS = frozenset(
    {"effect_runtime_result", "EffectRuntimeRejected"}
)


def _effect_runtime_export(name: str) -> Any:
    if name in globals():
        return globals()[name]
    from .control_plane import effect_runtime

    return getattr(effect_runtime, name)


def __getattr__(name: str) -> Any:
    if name in _LAZY_EFFECT_RUNTIME_EXPORTS:
        return _effect_runtime_export(name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted({*globals(), *_LAZY_EFFECT_RUNTIME_EXPORTS})


@lru_cache(maxsize=4)
def _resolve(evidence: bool, planning: bool) -> dict[str, Any]:
    runtime_result = _effect_runtime_export("effect_runtime_result")
    return cast(dict[str, Any], runtime_result(
        "explore.configuration.resolve",
        {
            "evidence_enabled": evidence,
            "planning_enabled": planning,
        },
    ))


def explore_configuration(graph: Any, harness: Any = None) -> dict[str, Any]:
    graph = graph if isinstance(graph, Mapping) else {}
    harness = harness if isinstance(harness, Mapping) else {}
    return dict(_resolve(graph.get("enabled") is True, harness.get("enabled") is True))


def compact_explore_graph_policy(value: Any, harness: Any = None) -> dict[str, bool]:
    """Graph is the evidence layer, including for legacy planning-only policies."""
    return {"enabled": explore_configuration(value, harness)["evidence_enabled"]}


def plan_explore_configuration(
    current: Mapping[str, Any], changes: Mapping[str, Any]
) -> dict[str, Any]:
    runtime_result = _effect_runtime_export("effect_runtime_result")
    rejected_type = cast(
        type[BaseException], _effect_runtime_export("EffectRuntimeRejected")
    )
    try:
        return cast(dict[str, Any], runtime_result(
            "explore.configuration.plan",
            {"current": dict(current), "changes": dict(changes)},
        ))
    except rejected_type as exc:
        raise ValueError(str(exc)) from exc
