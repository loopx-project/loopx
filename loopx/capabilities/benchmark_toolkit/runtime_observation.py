"""Compact, provider-neutral runtime observation for benchmark monitors."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from enum import Enum

from .experiment_identity import Payload, PayloadView, experiment_run_key

BENCHMARK_RUNTIME_OBSERVATION_SCHEMA_VERSION = "benchmark_runtime_observation_v0"

_RUN_STATUSES = {"planned", "running", "completed", "runner_invalid", "cancelled"}
_RUN_STATUS_TRANSITIONS = {
    "planned": _RUN_STATUSES,
    "running": {"running", "completed", "runner_invalid", "cancelled"},
    "completed": {"completed"},
    # A runner may fail closed before post-run evidence is fully reconciled.
    # Permit the same stable run to advance once to a validated completed row;
    # completed and cancelled rows remain immutable.
    "runner_invalid": {"runner_invalid", "completed"},
    "cancelled": {"cancelled"},
}
_TERMINAL_RUN_STATUSES = {"completed", "runner_invalid", "cancelled"}


class BenchmarkExperimentBoardValidationError(ValueError):
    """A board rejection whose diagnostic is safe for caller-facing output.

    Messages must contain only fixed contract text or normalized status values,
    never paths, raw field names, or values from unvalidated input.
    """


class BenchmarkJobReceiptState(str, Enum):
    """Whether the provider bound runtime evidence to exactly one admitted job."""

    RESOLVED = "resolved"
    MISSING = "missing"
    AMBIGUOUS = "ambiguous"


class BenchmarkRunnerOwnerState(str, Enum):
    """Liveness of the exact runner owner after provider-defined startup grace."""

    ALIVE = "alive"
    ABSENT_AFTER_GRACE = "absent_after_grace"
    UNKNOWN = "unknown"


class BenchmarkRuntimeClassification(str, Enum):
    """Public-safe monitor classification for one admitted run."""

    NOT_ADMITTED = "not_admitted"
    RUNNING_QUALIFIED = "running_qualified"
    TERMINAL_PENDING_RECONCILE = "terminal_pending_reconcile"
    RUNNER_INVALID_PENDING_RECONCILE = "runner_invalid_pending_reconcile"
    RUNTIME_AUTHORITY_UNRESOLVED = "runtime_authority_unresolved"
    RUNNER_LOST_PENDING_RECONCILE = "runner_lost_pending_reconcile"
    STARTUP_OR_LIVENESS_UNRESOLVED = "startup_or_liveness_unresolved"


class BenchmarkRuntimeTransition(str, Enum):
    """Provider-owned next transition; this reducer never performs it."""

    NONE = "none"
    WRITE_TERMINAL_THEN_RELEASE = "write_terminal_then_release"
    WRITE_RUNNER_INVALID_THEN_RELEASE = "write_runner_invalid_then_release"
    REPAIR_RUNTIME_AUTHORITY = "repair_runtime_authority"
    REOBSERVE_AFTER_STARTUP_GRACE = "reobserve_after_startup_grace"


def _coerce_enum(value: str | Enum, enum_type: type[Enum], *, field: str) -> Enum:
    try:
        return enum_type(value)
    except ValueError as exc:
        raise ValueError(f"invalid_{field}") from exc


def _require_bool(value: bool, *, field: str) -> bool:
    if not isinstance(value, bool):
        raise TypeError(f"{field}_must_be_boolean")
    return value


def benchmark_run_status_is_terminal(value: object) -> bool:
    """Return whether a normalized run status closes its lifecycle."""

    return isinstance(value, str) and value in _TERMINAL_RUN_STATUSES


def _validate_benchmark_run_status_transition(
    existing: PayloadView, candidate: PayloadView
) -> None:
    existing_status = str(existing.get("status") or "")
    candidate_status = str(candidate.get("status") or "")
    if candidate_status not in _RUN_STATUS_TRANSITIONS.get(existing_status, set()):
        raise BenchmarkExperimentBoardValidationError(
            f"benchmark run status cannot move from {existing_status} to {candidate_status}"
        )


def _benchmark_experiment_board_observed_at(payload: PayloadView) -> datetime:
    return datetime.fromisoformat(str(payload["observed_at"]))


def _advance_reconciled_benchmark_experiment_board_row(
    selected: Payload,
    candidate: Payload,
) -> tuple[Payload, bool]:
    if selected == candidate:
        return selected, False

    selected_status = str(selected["status"])
    candidate_status = str(candidate["status"])
    if (
        selected_status in _TERMINAL_RUN_STATUSES
        and candidate_status in _TERMINAL_RUN_STATUSES
        and candidate_status != selected_status
    ):
        raise ValueError(
            "benchmark experiment board sources contain conflicting terminal states"
        )

    selected_at = _benchmark_experiment_board_observed_at(selected)
    candidate_at = _benchmark_experiment_board_observed_at(candidate)
    if candidate_at == selected_at:
        raise ValueError(
            "benchmark experiment board sources contain ambiguous rows at "
            "the same observed_at timestamp"
        )
    if candidate_at < selected_at:
        return selected, True
    if selected_status in _TERMINAL_RUN_STATUSES:
        if candidate_status in _TERMINAL_RUN_STATUSES:
            return candidate, False
        return selected, True
    if candidate_status not in _RUN_STATUS_TRANSITIONS[selected_status]:
        return selected, True
    return candidate, False


def _select_reconciled_benchmark_experiment_board_row(
    current: Payload | None,
    candidates: list[Payload],
) -> tuple[Payload, int]:
    ordered = sorted(candidates, key=_benchmark_experiment_board_observed_at)
    selected = current
    stale_skipped = 0
    for candidate in ordered:
        if selected is None:
            selected = candidate
            continue
        selected, skipped = _advance_reconciled_benchmark_experiment_board_row(
            selected,
            candidate,
        )
        stale_skipped += int(skipped)

    if selected is None:
        raise ValueError("benchmark experiment board reconcile requires source rows")
    return selected, stale_skipped


def reconcile_normalized_benchmark_experiment_board_rows(
    normalized_rows: Sequence[Payload],
    normalized_sources: Sequence[Payload],
) -> tuple[list[Payload], dict[str, int]]:
    """Fold normalized provider board shards into one monotonic canonical projection."""

    if not normalized_sources:
        raise ValueError("benchmark experiment board reconcile requires source rows")

    existing_by_key = {experiment_run_key(row): row for row in normalized_rows}
    candidates_by_key: dict[tuple[str, str, str, str], list[Payload]] = {}
    for row in normalized_sources:
        candidates_by_key.setdefault(experiment_run_key(row), []).append(row)

    result_by_key = dict(existing_by_key)
    counts = {
        "source_row_count": len(normalized_sources),
        "candidate_run_count": len(candidates_by_key),
        "inserted": 0,
        "updated": 0,
        "unchanged": 0,
        "stale_skipped": 0,
    }
    for key, candidates in candidates_by_key.items():
        current = existing_by_key.get(key)
        selected, stale_skipped = _select_reconciled_benchmark_experiment_board_row(
            current, candidates
        )
        counts["stale_skipped"] += stale_skipped
        result_by_key[key] = selected
        if current is None:
            counts["inserted"] += 1
        elif current == selected:
            counts["unchanged"] += 1
        else:
            counts["updated"] += 1

    ordered_keys = [experiment_run_key(row) for row in normalized_rows]
    ordered_keys.extend(key for key in candidates_by_key if key not in existing_by_key)
    return [result_by_key[key] for key in ordered_keys], counts


def build_benchmark_runtime_observation(
    *,
    admission_active: bool,
    job_receipt_state: str | BenchmarkJobReceiptState,
    runner_owner_state: str | BenchmarkRunnerOwnerState,
    terminal_result_present: bool = False,
    typed_fatal_runner_error: bool = False,
) -> dict[str, object]:
    """Reduce provider facts without treating the admission ledger as liveness.

    The caller owns process discovery, startup-grace policy, terminal writes, and
    slot release.  This helper only classifies compact facts and never records a
    run identity, process argument, path, or raw error.
    """

    admitted = _require_bool(admission_active, field="admission_active")
    terminal = _require_bool(
        terminal_result_present,
        field="terminal_result_present",
    )
    fatal_error = _require_bool(
        typed_fatal_runner_error,
        field="typed_fatal_runner_error",
    )
    receipt = _coerce_enum(
        job_receipt_state,
        BenchmarkJobReceiptState,
        field="job_receipt_state",
    )
    owner = _coerce_enum(
        runner_owner_state,
        BenchmarkRunnerOwnerState,
        field="runner_owner_state",
    )

    if not admitted:
        classification = BenchmarkRuntimeClassification.NOT_ADMITTED
        transition = BenchmarkRuntimeTransition.NONE
        reconciliation_required = False
    elif receipt is not BenchmarkJobReceiptState.RESOLVED:
        classification = BenchmarkRuntimeClassification.RUNTIME_AUTHORITY_UNRESOLVED
        transition = BenchmarkRuntimeTransition.REPAIR_RUNTIME_AUTHORITY
        reconciliation_required = False
    elif terminal:
        classification = BenchmarkRuntimeClassification.TERMINAL_PENDING_RECONCILE
        transition = BenchmarkRuntimeTransition.WRITE_TERMINAL_THEN_RELEASE
        reconciliation_required = True
    elif fatal_error:
        classification = BenchmarkRuntimeClassification.RUNNER_INVALID_PENDING_RECONCILE
        transition = BenchmarkRuntimeTransition.WRITE_RUNNER_INVALID_THEN_RELEASE
        reconciliation_required = True
    elif owner is BenchmarkRunnerOwnerState.ALIVE:
        classification = BenchmarkRuntimeClassification.RUNNING_QUALIFIED
        transition = BenchmarkRuntimeTransition.NONE
        reconciliation_required = False
    elif owner is BenchmarkRunnerOwnerState.ABSENT_AFTER_GRACE:
        classification = BenchmarkRuntimeClassification.RUNNER_LOST_PENDING_RECONCILE
        transition = BenchmarkRuntimeTransition.WRITE_RUNNER_INVALID_THEN_RELEASE
        reconciliation_required = True
    else:
        classification = BenchmarkRuntimeClassification.STARTUP_OR_LIVENESS_UNRESOLVED
        transition = BenchmarkRuntimeTransition.REOBSERVE_AFTER_STARTUP_GRACE
        reconciliation_required = False

    healthy_active = classification is BenchmarkRuntimeClassification.RUNNING_QUALIFIED
    return {
        "schema_version": BENCHMARK_RUNTIME_OBSERVATION_SCHEMA_VERSION,
        "classification": classification.value,
        "healthy_active": healthy_active,
        "admission_active": admitted,
        "job_receipt_state": receipt.value,
        "runner_owner_state": owner.value,
        "terminal_result_present": terminal,
        "typed_fatal_runner_error": fatal_error,
        "ledger_occupancy_sufficient": False,
        "exact_runtime_authority_required": True,
        "reconciliation_required": reconciliation_required,
        "recommended_transition": transition.value,
        "public_boundary": {
            "run_identity_recorded": False,
            "process_arguments_recorded": False,
            "raw_error_recorded": False,
            "path_recorded": False,
        },
        "write_performed": False,
    }
