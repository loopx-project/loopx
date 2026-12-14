"""Python facade for TypeScript-owned material handoff projection helpers."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..effect_runtime import EffectRuntimeRejected, effect_runtime_result

MATERIAL_HANDOFF_NOTE_SCHEMA_VERSION = "handoff_note_v1"
MATERIAL_HANDOFF_PROJECTION_SCHEMA_VERSION = "agent_material_handoff_projection_v0"
MAX_MATERIAL_HANDOFF_REFS = 4


def project_material_frontier_for_handoff(
    frontier: Mapping[str, Any],
) -> dict[str, Any]:
    """Reduce a full frontier to bounded requirement refs and state counts."""

    try:
        result = effect_runtime_result(
            "agent.material_handoff.project_frontier",
            {"frontier": dict(frontier)},
        )
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from None
    if not isinstance(result, Mapping):
        raise RuntimeError("TypeScript agent.material_handoff.project_frontier returned invalid payload")
    return dict(result)


def build_material_handoff_note_v1(
    handoff_note: Mapping[str, Any],
    frontier: Mapping[str, Any],
) -> dict[str, Any]:
    """Attach a bounded frontier projection to an existing typed handoff note."""

    try:
        result = effect_runtime_result(
            "agent.material_handoff.build_note_v1",
            {"handoff_note": dict(handoff_note), "frontier": dict(frontier)},
        )
    except EffectRuntimeRejected as exc:
        raise ValueError(str(exc)) from None
    if not isinstance(result, Mapping):
        raise RuntimeError("TypeScript agent.material_handoff.build_note_v1 returned invalid payload")
    return dict(result)
