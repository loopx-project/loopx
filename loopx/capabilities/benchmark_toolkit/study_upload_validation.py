"""Validate attachments among active, normalized benchmark study records."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import cast

from .experiment_board import _as_map, benchmark_run_status_is_terminal
from .experiment_identity import experiment_run_key

PayloadView = Mapping[str, object]


class BenchmarkStudyArmRoleMismatch(ValueError):
    """A recorded run and its declared study arm disagree about the role."""

    def __init__(self) -> None:
        super().__init__("board row arm role does not match manifest")


def validate_study_arm_role(row: PayloadView, arm: PayloadView) -> None:
    if row["arm_role"] != arm["arm_role"]:
        raise BenchmarkStudyArmRoleMismatch()


def validate_case_insight_attachment(
    envelope: PayloadView, active_envelopes: Iterable[PayloadView]
) -> None:
    if envelope["record_kind"] != "case_insight_projection":
        return
    insight = _as_map(envelope["payload"])
    board_rows = [
        _as_map(candidate["payload"])
        for candidate in active_envelopes
        if candidate["record_kind"] == "experiment_board_row"
        and experiment_run_key(_as_map(candidate["payload"]))
        == experiment_run_key(insight)
    ]
    if len(board_rows) != 1:
        raise ValueError(
            "case-insight upload requires one active exact-run board record"
        )
    run = board_rows[0]
    if not benchmark_run_status_is_terminal(run["status"]):
        raise ValueError("case-insight upload requires a terminal run")
    if run["status"] != insight["outcome_status"]:
        raise ValueError("case insight outcome does not match its terminal run")
    if _as_map(run.get("insight")).get("status") != "complete":
        raise ValueError(
            "case-insight upload requires complete post-run analysis status"
        )


def _validate_upload_study_arm_roles(
    incoming: PayloadView, active_envelopes: Sequence[PayloadView],
) -> None:
    kind = incoming["record_kind"]
    if kind not in {"study_manifest", "experiment_board_row"}:
        return
    related = [
        item
        for item in active_envelopes
        if item["benchmark_id"] == incoming["benchmark_id"]
        and item["study_id"] == incoming["study_id"]
    ]
    manifest = next(
        (item for item in related if item["record_kind"] == "study_manifest"), None,
    )
    if manifest is None:
        return
    # Study manifests in this view have already passed envelope normalization.
    arms = cast(list[PayloadView], _as_map(manifest["payload"])["arms"])
    arms_by_id = {str(arm["arm_id"]): arm for arm in arms}
    runs = (
        [item for item in related if item["record_kind"] == "experiment_board_row"]
        if kind == "study_manifest" else [incoming]
    )
    for run in runs:
        row = _as_map(run["payload"])
        arm = arms_by_id.get(str(row["arm_id"]))
        if arm is not None:
            validate_study_arm_role(row, arm)


def validate_upload_attachments(
    incoming: PayloadView, active_envelopes: Sequence[PayloadView],
) -> None:
    _validate_upload_study_arm_roles(incoming, active_envelopes)
    for envelope in active_envelopes:
        validate_case_insight_attachment(envelope, active_envelopes)
