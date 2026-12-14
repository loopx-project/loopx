"""Supported progress-review operations for independently installed observers.

Core owns receipt validation, typed review decisions and acceptance inspection.
An observation grants no authority to settle a Turn or acknowledge an obligation.
"""
from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ..capabilities.progress_review.receipt import (
    PROGRESS_REVIEW_PENDING_REASON,
    PROGRESS_REVIEW_RECEIPT_SCHEMA_VERSION,
    PROGRESS_REVIEW_SIGNAL_RULE_VERSION,
    choice_drift_signal,
    noul_drift_signal,
    write_progress_review_receipt,
)
from ..control_plane.effect_runtime import EffectRuntimeRejected
from ..control_plane.work_items.autonomous_replan_ack import (
    AUTONOMOUS_REPLAN_ACK_MATERIAL_RUN_WINDOW,
    autonomous_replan_ack_recorded,
)
from ..control_plane.work_items.external_progress_review import external_progress_review_trigger
from ..control_plane.work_items.progress_observation import (
    normalize_progress_observation,
    typed_progress_repeat_trigger,
)
from ..control_plane.work_items.progress_result import ProgressResultClass

__all__ = [
    "AUTONOMOUS_REPLAN_ACK_MATERIAL_RUN_WINDOW",
    "PROGRESS_REVIEW_PENDING_REASON",
    "PROGRESS_REVIEW_RECEIPT_SCHEMA_VERSION",
    "PROGRESS_REVIEW_SIGNAL_RULE_VERSION",
    "EffectRuntimeRejected",
    "ProgressResultClass",
    "autonomous_replan_ack_recorded",
    "choice_drift_signal",
    "completion_requirements",
    "criterion_basis",
    "external_progress_review_trigger",
    "normalize_progress_observation",
    "noul_drift_signal",
    "typed_progress_repeat_trigger",
    "validate_evidence_scope",
    "write_progress_review_receipt",
]


def completion_requirements(
    *, registry_path: Path, runtime_root: str, goal_id: str, agent_id: str, todo_id: str,
) -> object:
    from ..control_plane.goals.acceptance import inspect_goal_acceptance

    return inspect_goal_acceptance(
        registry_path=registry_path, runtime_root=runtime_root, goal_id=goal_id,
        agent_id=agent_id, todo_id=todo_id,
    ).get("completion_requirements")


def criterion_basis(params: Mapping[str, object]) -> dict[str, Any]:
    from ..control_plane.effect_runtime import effect_runtime_result

    return effect_runtime_result("progress_review.criterion_basis", params)


def validate_evidence_scope(params: Mapping[str, object]) -> None:
    from ..control_plane.effect_runtime import effect_runtime_result

    effect_runtime_result("progress_review.evidence_scope", params)
