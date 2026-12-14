"""Use the public Core API. Keep pre-SDK imports confined to this compatibility path."""
from __future__ import annotations

from collections.abc import Mapping
from importlib.util import find_spec
from pathlib import Path
from typing import Any

if find_spec("loopx.extensions.progress_review") is not None:
    from loopx.extensions.progress_review import (
        AUTONOMOUS_REPLAN_ACK_MATERIAL_RUN_WINDOW,
        PROGRESS_REVIEW_PENDING_REASON,
        PROGRESS_REVIEW_RECEIPT_SCHEMA_VERSION,
        PROGRESS_REVIEW_SIGNAL_RULE_VERSION,
        EffectRuntimeRejected,
        ProgressResultClass,
        autonomous_replan_ack_recorded,
        choice_drift_signal,
        completion_requirements,
        criterion_basis,
        external_progress_review_trigger,
        normalize_progress_observation,
        noul_drift_signal,
        typed_progress_repeat_trigger,
        validate_evidence_scope,
        write_progress_review_receipt,
    )
else:
    from loopx.capabilities.progress_review.receipt import (
        PROGRESS_REVIEW_PENDING_REASON,
        PROGRESS_REVIEW_RECEIPT_SCHEMA_VERSION,
        PROGRESS_REVIEW_SIGNAL_RULE_VERSION,
        choice_drift_signal,
        noul_drift_signal,
        write_progress_review_receipt,
    )
    from loopx.control_plane.effect_runtime import EffectRuntimeRejected
    from loopx.control_plane.work_items.autonomous_replan_ack import (
        AUTONOMOUS_REPLAN_ACK_MATERIAL_RUN_WINDOW,
        autonomous_replan_ack_recorded,
    )
    from loopx.control_plane.work_items.external_progress_review import external_progress_review_trigger
    from loopx.control_plane.work_items.progress_observation import (
        normalize_progress_observation,
        typed_progress_repeat_trigger,
    )
    from loopx.control_plane.work_items.progress_result import ProgressResultClass

    def completion_requirements(
        *, registry_path: Path, runtime_root: str, goal_id: str, agent_id: str, todo_id: str,
    ) -> object:
        from loopx.control_plane.goals.acceptance import inspect_goal_acceptance

        return inspect_goal_acceptance(
            registry_path=registry_path, runtime_root=runtime_root, goal_id=goal_id,
            agent_id=agent_id, todo_id=todo_id,
        ).get("completion_requirements")

    def criterion_basis(params: Mapping[str, object]) -> dict[str, Any]:
        from loopx.control_plane.effect_runtime import effect_runtime_result

        return effect_runtime_result("progress_review.criterion_basis", params)

    def validate_evidence_scope(params: Mapping[str, object]) -> None:
        from loopx.control_plane.effect_runtime import effect_runtime_result

        effect_runtime_result("progress_review.evidence_scope", params)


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
