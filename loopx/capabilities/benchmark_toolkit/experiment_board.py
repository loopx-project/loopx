from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from pathlib import Path

from ...domain_state import default_domain_state_file_path, upsert_domain_state_jsonl
from .experiment_identity import (
    ARM_ROLES,
    Payload as Payload,
    PayloadView as PayloadView,
    _INSIGHT_STATUSES as _INSIGHT_STATUSES,
    _artifact_ref as _artifact_ref,
    _as_list as _as_list,
    _as_map as _as_map,
    _countability as _countability,
    _finite_number as _finite_number,
    _insight as _insight,
    _metric_map as _metric_map,
    _non_negative_int as _non_negative_int,
    _optional_token as _optional_token,
    _orchestrator_runtime as _orchestrator_runtime,
    _orchestrator_runtime_key as _orchestrator_runtime_key,
    _reject_unknown_fields as _reject_unknown_fields,
    _strip_domain_state_key as _strip_domain_state_key,
    _timestamp as _timestamp,
    experiment_run_key,
    experiment_token_text as _token,
)
from .factorial_contrast import (
    build_benchmark_factorial_contrasts,
    build_benchmark_metric_delta,
)
from .public_trajectory import (
    _format_metric as _format_metric,
    _format_orchestrator_runtime as _format_orchestrator_runtime,
    _join_codes as _join_codes,
    _render_table_section as _render_table_section,
    render_benchmark_experiment_board_markdown as render_benchmark_experiment_board_markdown,
)
from .runtime_observation import (
    BenchmarkExperimentBoardValidationError as BenchmarkExperimentBoardValidationError,
    _RUN_STATUSES as _RUN_STATUSES,
    _RUN_STATUS_TRANSITIONS as _RUN_STATUS_TRANSITIONS,
    _TERMINAL_RUN_STATUSES as _TERMINAL_RUN_STATUSES,
    _advance_reconciled_benchmark_experiment_board_row as _advance_reconciled_benchmark_experiment_board_row,
    _benchmark_experiment_board_observed_at as _benchmark_experiment_board_observed_at,
    _select_reconciled_benchmark_experiment_board_row as _select_reconciled_benchmark_experiment_board_row,
    _validate_benchmark_run_status_transition as _validate_benchmark_run_status_transition,
    benchmark_run_status_is_terminal as benchmark_run_status_is_terminal,
    reconcile_normalized_benchmark_experiment_board_rows,
)
from .cost_attribution import (
    COST_ATTRIBUTION_EFFORT_INT_FIELDS,
    COST_ATTRIBUTION_NON_NEGATIVE_EFFORT_FLOAT_FIELDS,
    COST_ATTRIBUTION_SIGNED_EFFORT_FLOAT_FIELDS,
)
from .token_capacity import (
    CONTEXT_POLICY_EFFORT_TELEMETRY_FIELDS,
    normalize_operator_counts,
)

BENCHMARK_EXPERIMENT_BOARD_ROW_SCHEMA_VERSION = "benchmark_experiment_board_row_v0"
BENCHMARK_EXPERIMENT_BOARD_SCHEMA_VERSION = "benchmark_experiment_board_v0"
BENCHMARK_EXPERIMENT_BOARD_LEDGER_FILENAME = "experiment-board.jsonl"

ACTIVE_CLOCK_EFFORT_INT_FIELDS = (
    "active_compute_ms",
    "excluded_non_active_ms",
)
CONTROL_PLANE_OVERHEAD_EFFORT_FLOAT_FIELDS = (
    "control_plane_wall_overhead_ratio",
    "control_plane_context_overhead_ratio",
    "control_plane_tool_overhead_ratio",
)
CONTROL_PLANE_OVERHEAD_MAX_RATIO = 0.05

_CLAIM_SCOPES = {"matched_study", "diagnostic_only", "inventory_only"}
_TREATMENT_FIDELITY = {"qualified", "failed", "pending", "not_applicable"}

_ROW_FIELDS = {
    "schema_version",
    "benchmark_id",
    "study_id",
    "case_id",
    "run_id",
    "arm_id",
    "arm_role",
    "attempt",
    "status",
    "observed_at",
    "model_id",
    "protocol_id",
    "comparison_protocol_id",
    "runner_revision",
    "orchestrator_runtime",
    "comparison_anchor_run_id",
    "claim_scope",
    "primary_metric",
    "guardrail_metrics",
    "metrics",
    "countability",
    "treatment_fidelity",
    "effort",
    "insight",
}


def _effort(value: object) -> Payload:
    if value in (None, {}):
        return {}
    if not isinstance(value, Mapping):
        raise TypeError("effort must be an object")
    view = _as_map(value)
    int_fields = (
        "duration_ms",
        "agent_steps",
        "goal_turns",
        "token_count",
        *ACTIVE_CLOCK_EFFORT_INT_FIELDS,
        *CONTEXT_POLICY_EFFORT_TELEMETRY_FIELDS,
        *COST_ATTRIBUTION_EFFORT_INT_FIELDS,
    )
    non_negative_float_fields = (
        "estimated_cost_usd",
        *CONTROL_PLANE_OVERHEAD_EFFORT_FLOAT_FIELDS,
        *COST_ATTRIBUTION_NON_NEGATIVE_EFFORT_FLOAT_FIELDS,
    )
    signed_float_fields = COST_ATTRIBUTION_SIGNED_EFFORT_FLOAT_FIELDS
    _reject_unknown_fields(
        view,
        allowed={
            *int_fields,
            *non_negative_float_fields,
            *signed_float_fields,
            "operator_counts",
        },
        field="effort",
    )
    result: Payload = {}
    for field in int_fields:
        if field in view:
            result[field] = _non_negative_int(view[field], field=f"effort.{field}")
    for field in non_negative_float_fields:
        if field in view:
            parsed = _finite_number(
                view[field],
                field=f"effort.{field}",
                non_negative=True,
            )
            if field in CONTROL_PLANE_OVERHEAD_EFFORT_FLOAT_FIELDS and parsed > 1.0:
                raise ValueError(f"effort.{field} must be <= 1.0")
            result[field] = parsed
    for field in signed_float_fields:
        if field in view:
            result[field] = _finite_number(
                view[field],
                field=f"effort.{field}",
                non_negative=False,
            )
    if "duration_ms" in result:
        wall_ms = int(result["duration_ms"])  # type: ignore[call-overload]
        active_ms = (
            int(result["active_compute_ms"])  # type: ignore[call-overload]
            if "active_compute_ms" in result
            else None
        )
        excluded_ms = (
            int(result["excluded_non_active_ms"])  # type: ignore[call-overload]
            if "excluded_non_active_ms" in result
            else None
        )
        if active_ms is not None and active_ms > wall_ms:
            raise ValueError("effort.active_compute_ms cannot exceed effort.duration_ms")
        if excluded_ms is not None and excluded_ms > wall_ms:
            raise ValueError("effort.excluded_non_active_ms cannot exceed effort.duration_ms")
        if active_ms is not None and excluded_ms is not None and active_ms + excluded_ms > wall_ms:
            raise ValueError(
                "effort.active_compute_ms + effort.excluded_non_active_ms cannot exceed effort.duration_ms"
            )
    if "operator_counts" in view:
        result["operator_counts"] = normalize_operator_counts(
            view["operator_counts"],
            field="effort.operator_counts",
            validate_int=lambda v, f: _non_negative_int(v, field=f),
        )
    return result


def normalize_benchmark_experiment_board_row(
    payload: PayloadView,
) -> Payload:
    """Validate and compact one public-safe benchmark experiment-board row."""

    if not isinstance(payload, Mapping):
        raise TypeError("benchmark experiment board row must be an object")
    _reject_unknown_fields(payload, allowed=_ROW_FIELDS, field="row")
    if payload.get("schema_version") != BENCHMARK_EXPERIMENT_BOARD_ROW_SCHEMA_VERSION:
        raise ValueError("benchmark experiment board row schema mismatch")

    arm_role = _token(payload.get("arm_role"), field="arm_role")
    if arm_role not in ARM_ROLES:
        raise ValueError("arm_role is unsupported")
    status = _token(payload.get("status"), field="status")
    if status not in _RUN_STATUSES:
        raise ValueError("status is unsupported")
    claim_scope = _token(payload.get("claim_scope"), field="claim_scope")
    if claim_scope not in _CLAIM_SCOPES:
        raise ValueError("claim_scope is unsupported")
    if arm_role == "explore" and claim_scope != "diagnostic_only":
        raise ValueError("explore rows must use diagnostic_only claim_scope")

    treatment_fidelity = _token(
        payload.get("treatment_fidelity"), field="treatment_fidelity"
    )
    if treatment_fidelity not in _TREATMENT_FIDELITY:
        raise ValueError("treatment_fidelity is unsupported")
    comparison_anchor_run_id = _optional_token(
        payload.get("comparison_anchor_run_id"), field="comparison_anchor_run_id"
    )
    if arm_role == "baseline":
        if comparison_anchor_run_id is not None:
            raise ValueError("baseline rows cannot name comparison_anchor_run_id")
        if treatment_fidelity != "not_applicable":
            raise ValueError("baseline rows must use not_applicable treatment_fidelity")
    elif comparison_anchor_run_id is None:
        raise ValueError("non-baseline rows must name comparison_anchor_run_id")
    elif treatment_fidelity == "not_applicable":
        raise ValueError(
            "non-baseline rows cannot use not_applicable treatment_fidelity"
        )

    metrics = _metric_map(payload.get("metrics", {}))
    primary_metric = _token(payload.get("primary_metric"), field="primary_metric")
    raw_guardrails = payload.get("guardrail_metrics", [])
    if not isinstance(raw_guardrails, list) or len(raw_guardrails) > 12:
        raise ValueError("guardrail_metrics must be a list with at most 12 entries")
    guardrails: list[str] = []
    for raw_guardrail in raw_guardrails:
        guardrail = _token(raw_guardrail, field="guardrail_metrics")
        if guardrail not in guardrails:
            guardrails.append(guardrail)
    if primary_metric in guardrails:
        raise ValueError("primary_metric cannot also be a guardrail metric")

    countability = _countability(payload.get("countability"))
    if countability["official_result_present"]:
        if primary_metric not in metrics:
            raise BenchmarkExperimentBoardValidationError(
                "official result must include primary_metric"
            )
        missing_guardrails = [name for name in guardrails if name not in metrics]
        if missing_guardrails:
            raise BenchmarkExperimentBoardValidationError(
                "official result is missing declared guardrail metrics"
            )
    if countability["score_countable"]:
        if status != "completed":
            raise BenchmarkExperimentBoardValidationError(
                "score_countable requires completed status"
            )
        if not countability["integrity_qualified"]:
            raise BenchmarkExperimentBoardValidationError(
                "score_countable requires integrity_qualified"
            )
        if not countability["official_result_present"]:
            raise BenchmarkExperimentBoardValidationError(
                "score_countable requires official_result_present"
            )

    row: Payload = {
        "schema_version": BENCHMARK_EXPERIMENT_BOARD_ROW_SCHEMA_VERSION,
        "benchmark_id": _token(payload.get("benchmark_id"), field="benchmark_id"),
        "study_id": _token(payload.get("study_id"), field="study_id"),
        "case_id": _token(payload.get("case_id"), field="case_id"),
        "run_id": _token(payload.get("run_id"), field="run_id"),
        "arm_id": _token(payload.get("arm_id"), field="arm_id"),
        "arm_role": arm_role,
        "attempt": _non_negative_int(payload.get("attempt"), field="attempt"),
        "status": status,
        "observed_at": _timestamp(payload.get("observed_at"), field="observed_at"),
        "model_id": _token(payload.get("model_id"), field="model_id"),
        "protocol_id": _token(payload.get("protocol_id"), field="protocol_id"),
        "comparison_protocol_id": _token(
            payload.get("comparison_protocol_id"), field="comparison_protocol_id"
        ),
        "claim_scope": claim_scope,
        "primary_metric": primary_metric,
        "guardrail_metrics": guardrails,
        "metrics": metrics,
        "countability": countability,
        "treatment_fidelity": treatment_fidelity,
        "effort": _effort(payload.get("effort")),
        "insight": _insight(payload.get("insight")),
    }
    runner_revision = _optional_token(
        payload.get("runner_revision"), field="runner_revision"
    )
    if runner_revision is not None:
        row["runner_revision"] = runner_revision
    orchestrator_runtime = _orchestrator_runtime(payload.get("orchestrator_runtime"))
    if orchestrator_runtime is not None:
        row["orchestrator_runtime"] = orchestrator_runtime
    if comparison_anchor_run_id is not None:
        row["comparison_anchor_run_id"] = comparison_anchor_run_id
    return row


def benchmark_experiment_board_row_key(payload: PayloadView) -> dict[str, str]:
    normalized = normalize_benchmark_experiment_board_row(
        _strip_domain_state_key(payload)
    )
    return {
        "schema_version": BENCHMARK_EXPERIMENT_BOARD_ROW_SCHEMA_VERSION,
        "benchmark_id": str(normalized["benchmark_id"]),
        "study_id": str(normalized["study_id"]),
        "case_id": str(normalized["case_id"]),
        "run_id": str(normalized["run_id"]),
    }


def default_benchmark_experiment_board_path(
    *, project: str | Path = ".", goal_id: str
) -> Path:
    return default_domain_state_file_path(
        project=project,
        goal_id=goal_id,
        domain_pack="benchmark_toolkit",
        filename=BENCHMARK_EXPERIMENT_BOARD_LEDGER_FILENAME,
    )


def read_benchmark_experiment_board_rows(
    ledger_path: str | Path,
) -> list[Payload]:
    path = Path(ledger_path).expanduser()
    if not path.exists():
        return []
    rows: list[Payload] = []
    for index, line in enumerate(
        path.read_text(encoding="utf-8").split("\n"), start=1
    ):
        if not line.strip():
            continue
        try:
            payload = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid experiment-board JSONL row {index}") from exc
        if not isinstance(payload, Mapping):
            raise TypeError(f"invalid experiment-board JSONL row {index}")
        rows.append(
            normalize_benchmark_experiment_board_row(
                _strip_domain_state_key(_as_map(payload))
            )
        )
    return rows


def preview_benchmark_experiment_board_upsert(
    rows: Iterable[PayloadView], payload: PayloadView
) -> tuple[list[Payload], str]:
    normalized_rows = [
        normalize_benchmark_experiment_board_row(dict(row)) for row in rows
    ]
    candidate = normalize_benchmark_experiment_board_row(payload)
    candidate_key = benchmark_experiment_board_row_key(candidate)
    output: list[Payload] = []
    status = "inserted"
    for row in normalized_rows:
        if benchmark_experiment_board_row_key(row) == candidate_key:
            if status == "inserted":
                _validate_benchmark_run_status_transition(row, candidate)
                output.append(candidate)
                status = "updated"
            continue
        output.append(row)
    if status == "inserted":
        output.append(candidate)
    return output, status


def _merge_benchmark_experiment_board_domain_row(
    existing: Payload, candidate: Payload
) -> Payload:
    _validate_benchmark_run_status_transition(
        normalize_benchmark_experiment_board_row(_strip_domain_state_key(existing)),
        normalize_benchmark_experiment_board_row(_strip_domain_state_key(candidate)),
    )
    return candidate


def upsert_benchmark_experiment_board_row(
    ledger_path: str | Path, payload: PayloadView
) -> Payload:
    row = normalize_benchmark_experiment_board_row(payload)
    write = upsert_domain_state_jsonl(
        ledger_path,
        row,
        key=dict(benchmark_experiment_board_row_key(row)),
        existing_key_fn=benchmark_experiment_board_row_key,
        merge_existing_fn=_merge_benchmark_experiment_board_domain_row,
    )
    return {
        "ok": True,
        "schema_version": BENCHMARK_EXPERIMENT_BOARD_ROW_SCHEMA_VERSION,
        "row": row,
        "write": write,
    }


def _benchmark_experiment_board_row_key_tuple(
    payload: PayloadView,
) -> tuple[str, str, str, str]:
    return experiment_run_key(benchmark_experiment_board_row_key(payload))


def preview_benchmark_experiment_board_reconcile(
    rows: Iterable[PayloadView],
    source_rows: Iterable[PayloadView],
) -> tuple[list[Payload], dict[str, int]]:
    """Fold provider-owned board shards into one monotonic canonical projection."""

    normalized_rows = [
        normalize_benchmark_experiment_board_row(dict(row)) for row in rows
    ]
    normalized_sources = [
        normalize_benchmark_experiment_board_row(dict(row)) for row in source_rows
    ]
    return reconcile_normalized_benchmark_experiment_board_rows(
        normalized_rows,
        normalized_sources,
    )


def _build_comparison(
    candidate: PayloadView, anchor: PayloadView | None
) -> Payload:
    reasons: list[str] = []
    warnings: list[str] = []
    if anchor is None:
        reasons.append("comparison_anchor_run_missing")
    else:
        standard_roles = {"control", "treatment"}
        anchor_role = anchor.get("arm_role")
        if candidate.get("arm_role") in standard_roles:
            if anchor_role != "baseline":
                reasons.append("standard_arm_anchor_is_not_baseline")
        elif anchor_role not in {"baseline", "control", "treatment"}:
            reasons.append("explore_anchor_role_unsupported")
        for field in ("benchmark_id", "study_id", "case_id", "model_id"):
            if anchor.get(field) != candidate.get(field):
                reasons.append(f"{field}_mismatch")
        if anchor.get("comparison_protocol_id") != candidate.get(
            "comparison_protocol_id"
        ):
            reasons.append("comparison_protocol_mismatch")
        elif anchor.get("protocol_id") != candidate.get("protocol_id"):
            warnings.append("exact_protocol_revision_differs")
        if anchor.get("primary_metric") != candidate.get("primary_metric"):
            reasons.append("primary_metric_mismatch")
        if not _as_map(anchor.get("countability")).get("score_countable"):
            reasons.append("comparison_anchor_score_uncountable")
        if not _as_map(candidate.get("countability")).get("score_countable"):
            reasons.append("candidate_score_uncountable")
        if anchor_role in standard_roles and anchor.get("treatment_fidelity") != "qualified":
            reasons.append("comparison_anchor_treatment_fidelity_not_qualified")
        if candidate.get("treatment_fidelity") != "qualified":
            reasons.append("candidate_treatment_fidelity_not_qualified")

    metric_deltas: dict[str, Payload] = {}
    if anchor is not None:
        anchor_metrics = _as_map(anchor.get("metrics"))
        candidate_metrics = _as_map(candidate.get("metrics"))
        for name in sorted(set(anchor_metrics) & set(candidate_metrics)):
            metric_deltas[name] = build_benchmark_metric_delta(
                _as_map(anchor_metrics[name]),
                _as_map(candidate_metrics[name]),
            )
        primary_name = str(candidate.get("primary_metric") or "")
        if _as_map(metric_deltas.get(primary_name)).get(
            "comparison_unavailable_reason"
        ):
            reasons.append("primary_metric_definition_mismatch")

    return {
        "comparison_id": (
            f"{candidate.get('comparison_anchor_run_id')}->{candidate.get('run_id')}"
        ),
        "benchmark_id": candidate.get("benchmark_id"),
        "study_id": candidate.get("study_id"),
        "case_id": candidate.get("case_id"),
        "comparison_anchor_run_id": candidate.get("comparison_anchor_run_id"),
        "comparison_anchor_arm_role": anchor.get("arm_role") if anchor else None,
        "candidate_run_id": candidate.get("run_id"),
        "candidate_arm_id": candidate.get("arm_id"),
        "candidate_arm_role": candidate.get("arm_role"),
        "claim_scope": candidate.get("claim_scope"),
        "matched_pair_countable": not reasons,
        "reason_codes": reasons,
        "warning_codes": warnings,
        "primary_metric": candidate.get("primary_metric"),
        "metric_deltas": metric_deltas,
    }


def _row_sort_key(row: PayloadView) -> tuple[str, ...]:
    return (
        str(row.get("benchmark_id") or ""),
        str(row.get("study_id") or ""),
        str(row.get("case_id") or ""),
        str(row.get("observed_at") or ""),
        str(row.get("arm_role") or ""),
        str(row.get("arm_id") or ""),
        str(row.get("run_id") or ""),
    )


def _comparison_lane_counts(
    comparisons: Iterable[PayloadView],
    *,
    field: str,
    values: Iterable[str],
) -> dict[str, dict[str, int]]:
    items = list(comparisons)
    return {
        value: {
            "all": sum(1 for item in items if item.get(field) == value),
            "matched_pair_countable": sum(
                1
                for item in items
                if item.get(field) == value
                and item.get("matched_pair_countable") is True
            ),
        }
        for value in sorted(values)
    }


def build_benchmark_experiment_board(
    rows: Iterable[PayloadView],
    *,
    benchmark_id: str | None = None,
    study_id: str | None = None,
    four_arm_contract: PayloadView | None = None,
) -> Payload:
    normalized = [normalize_benchmark_experiment_board_row(dict(row)) for row in rows]
    if benchmark_id is not None:
        benchmark_filter = _token(benchmark_id, field="benchmark_id")
        normalized = [
            row for row in normalized if row["benchmark_id"] == benchmark_filter
        ]
    if study_id is not None:
        study_filter = _token(study_id, field="study_id")
        normalized = [row for row in normalized if row["study_id"] == study_filter]
    normalized.sort(key=_row_sort_key)

    factorial_contrasts = (
        build_benchmark_factorial_contrasts(normalized, four_arm_contract)
        if four_arm_contract is not None
        else []
    )

    by_run_key: dict[tuple[str, str, str, str], Payload] = {}
    for row in normalized:
        key = experiment_run_key(row)
        if key in by_run_key:
            raise ValueError("duplicate experiment-board run identity")
        by_run_key[key] = row
    comparisons: list[Payload] = []
    for row in normalized:
        if row["arm_role"] == "baseline":
            continue
        anchor_id = row.get("comparison_anchor_run_id")
        anchor_row = by_run_key.get(
            experiment_run_key(
                row, run_id=anchor_id if isinstance(anchor_id, str) else None
            )
        )
        comparisons.append(_build_comparison(row, anchor_row))

    role_counts = {
        role: sum(1 for row in normalized if row["arm_role"] == role)
        for role in sorted(ARM_ROLES)
    }
    comparison_arm_role_counts = _comparison_lane_counts(
        comparisons,
        field="candidate_arm_role",
        values=ARM_ROLES - {"baseline"},
    )
    comparison_claim_scope_counts = _comparison_lane_counts(
        comparisons,
        field="claim_scope",
        values=_CLAIM_SCOPES,
    )
    case_keys = {
        (row["benchmark_id"], row["study_id"], row["case_id"]) for row in normalized
    }
    orchestrator_runtime_counts: dict[str, int] = {}
    for row in normalized:
        runtime_key = _orchestrator_runtime_key(row)
        orchestrator_runtime_counts[runtime_key] = (
            orchestrator_runtime_counts.get(runtime_key, 0) + 1
        )
    return {
        "ok": True,
        "schema_version": BENCHMARK_EXPERIMENT_BOARD_SCHEMA_VERSION,
        "summary": {
            "run_count": len(normalized),
            "case_count": len(case_keys),
            "terminal_run_count": sum(
                1
                for row in normalized
                if row["status"] in {"completed", "runner_invalid", "cancelled"}
            ),
            "score_countable_run_count": sum(
                1
                for row in normalized
                if _as_map(row.get("countability")).get("score_countable")
            ),
            "comparison_count": len(comparisons),
            "matched_pair_countable_count": sum(
                1 for item in comparisons if item["matched_pair_countable"]
            ),
            "factorial_contrast_count": len(factorial_contrasts),
            "factorial_contrast_countable_count": sum(
                1
                for item in factorial_contrasts
                if item["factorial_contrast_countable"]
            ),
            "arm_role_counts": role_counts,
            "comparison_arm_role_counts": comparison_arm_role_counts,
            "comparison_claim_scope_counts": comparison_claim_scope_counts,
            "orchestrator_runtime_counts": dict(
                sorted(orchestrator_runtime_counts.items())
            ),
        },
        "runs": normalized,
        "comparisons": comparisons,
        "factorial_contrasts": factorial_contrasts,
        "agent_guidance": {
            "required_sequence": [
                "read_board_before_launch_or_case_selection",
                "upsert_preregistered_or_running_row_when_a_run_starts",
                "upsert_terminal_score_countability_effort_and_insight_status",
                "read_matched_comparisons_before_selecting_the_next_arm",
            ],
            "selection_boundary": (
                "Use only preregistered/public-safe candidate sources during solving; "
                "post-run private evidence belongs in benchmark_case_insight_v0, not this board."
            ),
            "claim_boundary": (
                "Only matched_pair_countable comparisons support paired claims; "
                "only factorial_contrast_countable projections support conditional "
                "effects or difference-in-differences; diagnostic_only explore rows "
                "remain a separate evidence lane."
            ),
            "next_action": (
                "upsert_first_run_row"
                if not normalized
                else "close_running_rows_or_review_matched_comparisons"
            ),
        },
        "public_boundary": {
            "raw_task_recorded": False,
            "raw_trajectory_recorded": False,
            "hidden_evaluation_recorded": False,
            "raw_verifier_output_recorded": False,
            "local_paths_recorded": False,
            "credentials_recorded": False,
        },
    }
