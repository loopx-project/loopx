"""Use the public Core API. Keep pre-SDK imports confined to this compatibility path."""
from __future__ import annotations

from collections.abc import Mapping
from importlib.util import find_spec
from pathlib import Path
from typing import Any


def _require_legacy_core() -> None:
    """A missing wheel file must not silently select private Core imports."""
    import csv
    from importlib.metadata import distributions
    from io import StringIO

    import loopx.extensions

    if hasattr(loopx.extensions, "PROGRESS_REVIEW_EXPORTS"):
        raise ImportError("Core is missing its declared loopx.extensions.progress_review API")
    package = find_spec("loopx.extensions")
    if package is None or not package.submodule_search_locations:
        raise ImportError("Cannot locate the active loopx.extensions package")
    roots = {Path(path).resolve() for path in package.submodule_search_locations}
    targets = {root / "progress_review.py" for root in roots}
    for owner in ("loopx-core", "loopx"):
        # The first metadata match need not own the imported package.
        for installed in distributions(name=owner):
            if Path(installed.locate_file("loopx/extensions")).resolve() not in roots:
                continue
            # Distribution.files can omit deleted paths on newer Python versions.
            record = installed.read_text("RECORD") or ""
            # RECORD may use absolute or relative paths. Resolve only SDK candidates.
            for row in csv.reader(StringIO(record, newline="")):
                if not row or not Path(row[0]).match("progress_review.py"):
                    continue
                if Path(installed.locate_file(row[0])).resolve() in targets:
                    raise ImportError(f"{owner} is missing its recorded loopx.extensions.progress_review API")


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
    _require_legacy_core()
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
