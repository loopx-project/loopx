"""Validate payloads, supersession, manifest alignment, and attachments for benchmark studies."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import cast

from .experiment_board import (
    _as_map,
    _reject_unknown_fields,
    benchmark_experiment_board_row_key,
    benchmark_run_status_is_terminal,
    preview_benchmark_experiment_board_upsert,
)
from .experiment_identity import (
    experiment_run_key,
    experiment_token_text as _token,
)
from .four_arm_contract import BENCHMARK_FOUR_ARM_CONTRACT_SCHEMA_VERSION
from .runtime_observation import (
    BENCHMARK_RUNTIME_OBSERVATION_SCHEMA_VERSION,
    build_benchmark_runtime_observation,
)

Payload = dict[str, object]
PayloadView = Mapping[str, object]

BENCHMARK_CASE_INSIGHT_PROJECTION_SCHEMA_VERSION = (
    "benchmark_case_insight_projection_v0"
)

_CONFIDENCE_LEVELS = {"low", "medium", "high"}
_EXPECTEDNESS = {"expected", "unexpected", "mixed", "unknown"}


def _as_map_list(value: object) -> list[Payload]:
    return (
        [_as_map(item) for item in value if isinstance(item, Mapping)]
        if isinstance(value, list)
        else []
    )


def _bounded_text(value: object, *, field: str, limit: int = 600) -> str:
    text = str(value or "").strip()
    if not text or len(text) > limit or "\x00" in text:
        raise ValueError(f"{field} must be bounded non-empty text")
    return text


def _require_bool_arg(value: object, *, field: str) -> bool:
    if not isinstance(value, bool):
        raise TypeError(f"{field}_must_be_boolean")
    return value


def _require_str_arg(value: object, *, field: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"invalid_{field}")
    return value


def _same_board_row(left: PayloadView, right: PayloadView) -> bool:
    return benchmark_experiment_board_row_key(
        left
    ) == benchmark_experiment_board_row_key(right)


def normalize_benchmark_case_insight_projection(
    payload: PayloadView,
) -> Payload:
    """Validate a redacted post-run insight; raw evidence has no schema slot."""

    if not isinstance(payload, Mapping):
        raise TypeError("benchmark case insight projection must be an object")
    _reject_unknown_fields(
        payload,
        allowed={
            "schema_version",
            "benchmark_id",
            "study_id",
            "case_id",
            "run_id",
            "outcome_status",
            "failure_class",
            "causal_summary",
            "expectedness",
            "implication",
            "next_probe",
            "confidence",
            "evidence_refs",
            "privacy_classification",
            "producer_redaction_attested",
        },
        field="case insight projection",
    )
    if (
        payload.get("schema_version")
        != BENCHMARK_CASE_INSIGHT_PROJECTION_SCHEMA_VERSION
    ):
        raise ValueError("benchmark case insight projection schema mismatch")
    if payload.get("privacy_classification") != "public_safe":
        raise ValueError("case insight projection must be public_safe")
    if payload.get("producer_redaction_attested") is not True:
        raise ValueError(
            "case insight projection requires producer redaction attestation"
        )
    expectedness = _token(payload.get("expectedness"), field="expectedness")
    confidence = _token(payload.get("confidence"), field="confidence")
    if expectedness not in _EXPECTEDNESS or confidence not in _CONFIDENCE_LEVELS:
        raise ValueError("case insight expectedness or confidence is unsupported")
    outcome_status = _token(payload.get("outcome_status"), field="outcome_status")
    if not benchmark_run_status_is_terminal(outcome_status):
        raise ValueError("case insight outcome_status must be terminal")
    raw_refs = payload.get("evidence_refs", [])
    if not isinstance(raw_refs, list) or len(raw_refs) > 16:
        raise ValueError("evidence_refs must contain at most 16 handles")
    evidence_refs = [_token(item, field="evidence_refs") for item in raw_refs]
    return {
        "schema_version": BENCHMARK_CASE_INSIGHT_PROJECTION_SCHEMA_VERSION,
        "benchmark_id": _token(payload.get("benchmark_id"), field="benchmark_id"),
        "study_id": _token(payload.get("study_id"), field="study_id"),
        "case_id": _token(payload.get("case_id"), field="case_id"),
        "run_id": _token(payload.get("run_id"), field="run_id"),
        "outcome_status": outcome_status,
        "failure_class": _token(payload.get("failure_class"), field="failure_class"),
        "causal_summary": _bounded_text(
            payload.get("causal_summary"), field="causal_summary"
        ),
        "expectedness": expectedness,
        "implication": _bounded_text(payload.get("implication"), field="implication"),
        "next_probe": _bounded_text(payload.get("next_probe"), field="next_probe"),
        "confidence": confidence,
        "evidence_refs": evidence_refs,
        "privacy_classification": "public_safe",
        "producer_redaction_attested": True,
    }


def _normalize_runtime_observation(payload: PayloadView) -> Payload:
    if payload.get("schema_version") != BENCHMARK_RUNTIME_OBSERVATION_SCHEMA_VERSION:
        raise ValueError("benchmark runtime observation schema mismatch")
    normalized = build_benchmark_runtime_observation(
        admission_active=_require_bool_arg(
            payload.get("admission_active"), field="admission_active"
        ),
        job_receipt_state=_require_str_arg(
            payload.get("job_receipt_state"), field="job_receipt_state"
        ),
        runner_owner_state=_require_str_arg(
            payload.get("runner_owner_state"), field="runner_owner_state"
        ),
        terminal_result_present=_require_bool_arg(
            payload.get("terminal_result_present"), field="terminal_result_present"
        ),
        typed_fatal_runner_error=_require_bool_arg(
            payload.get("typed_fatal_runner_error"), field="typed_fatal_runner_error"
        ),
    )
    if dict(payload) != normalized:
        raise ValueError(
            "runtime observation must match the canonical public projection"
        )
    return dict(normalized)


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
    incoming: PayloadView,
    active_envelopes: Sequence[PayloadView],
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
        (item for item in related if item["record_kind"] == "study_manifest"),
        None,
    )
    if manifest is None:
        return
    # Study manifests in this view have already passed envelope normalization.
    arms = cast(list[PayloadView], _as_map(manifest["payload"])["arms"])
    arms_by_id = {str(arm["arm_id"]): arm for arm in arms}
    runs = (
        [item for item in related if item["record_kind"] == "experiment_board_row"]
        if kind == "study_manifest"
        else [incoming]
    )
    for run in runs:
        row = _as_map(run["payload"])
        arm = arms_by_id.get(str(row["arm_id"]))
        if arm is not None:
            validate_study_arm_role(row, arm)


def validate_upload_attachments(
    incoming: PayloadView,
    active_envelopes: Sequence[PayloadView],
) -> None:
    _validate_upload_study_arm_roles(incoming, active_envelopes)
    for envelope in active_envelopes:
        validate_case_insight_attachment(envelope, active_envelopes)


def validate_upload_supersession(
    envelope: PayloadView,
    records: Sequence[PayloadView],
    *,
    active_envelopes_fn: Callable[[Iterable[PayloadView]], list[Payload]],
) -> None:
    envelopes = [_as_map(row.get("envelope")) for row in records]
    by_id = {str(item["record_id"]): item for item in envelopes}
    supersedes = envelope.get("supersedes_record_id")
    prior = (
        by_id.get(str(supersedes))
        if isinstance(supersedes, str) and supersedes
        else None
    )
    if envelope["record_kind"] == "study_manifest" and any(
        item["record_kind"] == "study_manifest"
        and item["benchmark_id"] == envelope["benchmark_id"]
        and item["study_id"] == envelope["study_id"]
        and item["record_id"] != envelope["record_id"]
        for item in envelopes
    ):
        raise ValueError(
            "study manifest comparison intent is immutable; use a new study_id"
        )
    if supersedes and prior is None:
        raise ValueError("superseded upload record does not exist")
    if supersedes == envelope["record_id"]:
        raise ValueError("an upload record cannot supersede itself")
    superseded_ids = {
        item["supersedes_record_id"]
        for item in envelopes
        if item.get("supersedes_record_id")
    }
    if supersedes in superseded_ids:
        raise ValueError("upload must supersede the current active record")
    envelope_payload = _as_map(envelope["payload"])
    if prior is not None:
        for field in ("producer_id", "benchmark_id", "study_id", "record_kind"):
            if prior[field] != envelope[field]:
                raise ValueError("supersession identity does not match prior record")
        old_payload = _as_map(prior["payload"])
        if envelope["record_kind"] == "experiment_board_row":
            if not _same_board_row(old_payload, envelope_payload):
                raise ValueError("board-row supersession must preserve run identity")
            preview_benchmark_experiment_board_upsert([old_payload], envelope_payload)
        elif envelope["record_kind"] == "case_insight_projection":
            for field in ("case_id", "run_id"):
                if old_payload[field] != envelope_payload[field]:
                    raise ValueError(
                        "case-insight supersession must preserve case and run identity"
                    )
        elif envelope["record_kind"] == "behavior_finding":
            if old_payload["finding_id"] != envelope_payload["finding_id"]:
                raise ValueError("finding supersession must preserve finding identity")

    if envelope["record_kind"] == "behavior_finding":
        related = [
            item
            for item in active_envelopes_fn(records)
            if item["record_kind"] == "behavior_finding"
            and item["benchmark_id"] == envelope["benchmark_id"]
            and item["study_id"] == envelope["study_id"]
            and _as_map(item["payload"]).get("finding_id")
            == envelope_payload.get("finding_id")
        ]
        if related and supersedes not in {item["record_id"] for item in related}:
            raise ValueError("changed finding upload requires explicit supersession")

    if envelope["record_kind"] == "experiment_board_row":
        related = [
            item
            for item in envelopes
            if item["record_kind"] == "experiment_board_row"
            and _same_board_row(_as_map(item["payload"]), envelope_payload)
            and item["record_id"] != envelope["record_id"]
        ]
        if related and not supersedes:
            raise ValueError("changed board-row upload requires explicit supersession")
        if related and supersedes not in {item["record_id"] for item in related}:
            raise ValueError("board-row upload must supersede its current run record")
    active_envelopes = active_envelopes_fn([*records, {"envelope": envelope}])
    validate_upload_attachments(envelope, active_envelopes)


def _validate_four_arm_manifest_alignment(
    study: PayloadView, four_arm_contract: PayloadView
) -> None:
    """Prevent a valid four-arm contract from being attached to another design."""

    if (
        four_arm_contract.get("schema_version")
        != BENCHMARK_FOUR_ARM_CONTRACT_SCHEMA_VERSION
    ):
        raise ValueError("four-arm contract schema mismatch")
    raw_arms = four_arm_contract.get("arms")
    if not isinstance(raw_arms, list):
        raise TypeError("four-arm contract arms must be a list")
    study_arms = {
        str(arm["arm_id"]): str(arm["arm_role"])
        for arm in _as_map_list(study.get("arms"))
    }
    contract_arms = {
        str(arm.get("arm_id") or ""): str(arm.get("arm_role") or "")
        for arm in raw_arms
        if isinstance(arm, Mapping)
    }
    if contract_arms != study_arms:
        raise ValueError("four-arm contract arms do not match the study manifest")


def validate_study_uploaded_manifests(
    envelopes: Sequence[PayloadView], study: PayloadView
) -> None:
    uploaded_manifests = [
        _as_map(envelope["payload"])
        for envelope in envelopes
        if envelope["record_kind"] == "study_manifest"
    ]
    if len(uploaded_manifests) > 1:
        raise ValueError("study upload store has multiple active manifests")
    if uploaded_manifests and uploaded_manifests[0] != study:
        raise ValueError(
            "study upload store manifest does not match dashboard manifest"
        )


def validate_study_board_rows_against_manifest(
    board_rows: Sequence[PayloadView],
    *,
    study: PayloadView,
    declared_cases: set[str],
    arms_by_id: Mapping[str, PayloadView],
    metric_by_name: Mapping[str, PayloadView],
    primary_metric: str,
) -> None:
    for row in board_rows:
        arm_id = str(row["arm_id"])
        if row["case_id"] not in declared_cases or arm_id not in arms_by_id:
            raise ValueError("board row is outside manifest coverage")
        validate_study_arm_role(row, arms_by_id[arm_id])
        if row["primary_metric"] != primary_metric:
            raise ValueError("board row primary metric does not match manifest")
        row_metrics = _as_map(row["metrics"])
        if set(row_metrics) - set(metric_by_name):
            raise ValueError("board row includes a metric absent from manifest catalog")
        for metric_name, raw_val in row_metrics.items():
            value_map = _as_map(raw_val)
            declared = metric_by_name[metric_name]
            if value_map.get("higher_is_better") != declared["higher_is_better"]:
                raise ValueError("board row metric direction does not match manifest")
            if value_map.get("unit") != declared.get("unit"):
                raise ValueError("board row metric unit does not match manifest")
            if declared["binary"] and value_map.get("value") not in {0, 1}:
                raise ValueError("binary benchmark metric must be 0 or 1")
        if row["comparison_protocol_id"] != study["comparison_protocol_id"]:
            raise ValueError("board row comparison protocol does not match manifest")


def validate_study_insights_against_manifest(
    insight_envelopes: Sequence[PayloadView],
    *,
    active_envelopes: Sequence[PayloadView],
    declared_cases: set[str],
) -> dict[tuple[str, str, str, str], Payload]:
    insights = {
        experiment_run_key(_as_map(envelope["payload"])): _as_map(envelope["payload"])
        for envelope in insight_envelopes
    }
    if len(insights) != len(insight_envelopes):
        raise ValueError("study upload store has multiple active insights for one run")
    for insight_envelope in insight_envelopes:
        insight = _as_map(insight_envelope["payload"])
        if insight["case_id"] not in declared_cases:
            raise ValueError("case insight is outside manifest coverage")
        validate_case_insight_attachment(insight_envelope, active_envelopes)
    return insights
