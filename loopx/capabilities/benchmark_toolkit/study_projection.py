"""Provider-neutral benchmark study, upload, and dashboard contracts."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import tempfile
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path

from ...control_plane.content_digest import BARE_SHA256_PATTERN
from ...file_lock import exclusive_file_lock
from .experiment_board import (
    BENCHMARK_EXPERIMENT_BOARD_ROW_SCHEMA_VERSION,
    _finite_number,
    _optional_token,
    _reject_unknown_fields,
    _timestamp,
    build_benchmark_experiment_board,
    normalize_benchmark_experiment_board_row,
)
from .experiment_identity import (
    ARM_ROLES,
    experiment_run_key,
    experiment_token_text as _token,
)
from .study_effort import (
    _metric_aggregate as _metric_aggregate,
    _sorted_value_counts as _sorted_value_counts,
    aggregate_selected_effort as _effort_aggregate,  # noqa: F401
    aggregate_terminal_effort as aggregate_terminal_effort,
    build_study_arm_details,
    build_study_case_matrix,
    build_study_contrast_summary,
    select_score_countable_cells,
)
from .study_upload_validation import (
    BENCHMARK_CASE_INSIGHT_PROJECTION_SCHEMA_VERSION as BENCHMARK_CASE_INSIGHT_PROJECTION_SCHEMA_VERSION,
    _CONFIDENCE_LEVELS as _CONFIDENCE_LEVELS,
    _EXPECTEDNESS as _EXPECTEDNESS,
    _as_map_list as _as_map_list,
    _bounded_text as _bounded_text,
    _normalize_runtime_observation as _normalize_runtime_observation,
    _require_bool_arg as _require_bool_arg,
    _require_str_arg as _require_str_arg,
    _same_board_row as _same_board_row,
    _validate_four_arm_manifest_alignment as _validate_four_arm_manifest_alignment,
    normalize_benchmark_case_insight_projection as normalize_benchmark_case_insight_projection,
    validate_case_insight_attachment as validate_case_insight_attachment,
    validate_study_arm_role as validate_study_arm_role,
    validate_study_board_rows_against_manifest,
    validate_study_insights_against_manifest,
    validate_study_uploaded_manifests,
    validate_upload_attachments as validate_upload_attachments,
    validate_upload_supersession,
)

Payload = dict[str, object]
PayloadView = Mapping[str, object]

BENCHMARK_STUDY_MANIFEST_SCHEMA_VERSION = "benchmark_study_manifest_v0"
BENCHMARK_UPLOAD_ENVELOPE_SCHEMA_VERSION = "benchmark_upload_envelope_v0"
BENCHMARK_UPLOAD_READBACK_RECEIPT_SCHEMA_VERSION = (
    "benchmark_upload_readback_receipt_v0"
)
BENCHMARK_LOCAL_UPLOAD_RECORD_SCHEMA_VERSION = "benchmark_local_upload_record_v0"
BENCHMARK_STUDY_DASHBOARD_SCHEMA_VERSION = "benchmark_study_dashboard_v0"

_METRIC_ROLES = {"primary", "guardrail", "supporting"}
_RECORD_KINDS = {
    "study_manifest",
    "experiment_board_row",
    "case_insight_projection",
    "runtime_observation",
    "behavior_finding",
}


def _as_map(value: object) -> Payload:
    return {str(k): v for k, v in value.items()} if isinstance(value, Mapping) else {}


def _as_int(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _canonical_digest(payload: PayloadView) -> str:
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _public_scalar(value: object, *, field: str) -> str | int | float | bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return _finite_number(value, field=field)
    return _token(value, field=field)


def _normalize_extension_metadata(value: object) -> Payload:
    if value in (None, {}):
        return {}
    if not isinstance(value, Mapping) or len(value) > 16:
        raise TypeError("extension_metadata must be a small object")
    output: Payload = {}
    for raw_key, raw_value in value.items():
        key = _token(raw_key, field="extension_metadata key")
        if isinstance(raw_value, list):
            if len(raw_value) > 16:
                raise ValueError("extension_metadata lists contain at most 16 items")
            output[key] = [
                _public_scalar(item, field=f"extension_metadata.{key}")
                for item in raw_value
            ]
        else:
            output[key] = _public_scalar(raw_value, field=f"extension_metadata.{key}")
    return dict(sorted(output.items()))


def normalize_benchmark_study_manifest(
    payload: PayloadView,
) -> Payload:
    """Validate a reusable study declaration without adding scoring authority."""

    if not isinstance(payload, Mapping):
        raise TypeError("benchmark study manifest must be an object")
    _reject_unknown_fields(
        payload,
        allowed={
            "schema_version",
            "benchmark_id",
            "study_id",
            "protocol_id",
            "comparison_protocol_id",
            "case_set",
            "factors",
            "arms",
            "baseline_arm_id",
            "metrics",
            "source_revisions",
            "labels",
            "extension_metadata",
            "privacy_classification",
        },
        field="study manifest",
    )
    if payload.get("schema_version") != BENCHMARK_STUDY_MANIFEST_SCHEMA_VERSION:
        raise ValueError("benchmark study manifest schema mismatch")
    if payload.get("privacy_classification") != "public_safe":
        raise ValueError("study manifest must use public_safe privacy classification")

    case_set = payload.get("case_set")
    if not isinstance(case_set, Mapping):
        raise TypeError("case_set must be an object")
    case_set_view = _as_map(case_set)
    _reject_unknown_fields(
        case_set_view,
        allowed={"case_set_id", "case_ids"},
        field="case_set",
    )
    raw_case_ids = case_set_view.get("case_ids")
    if (
        not isinstance(raw_case_ids, list)
        or not raw_case_ids
        or len(raw_case_ids) > 5000
    ):
        raise ValueError("case_set.case_ids must contain 1 to 5000 cases")
    case_ids = [_token(item, field="case_set.case_ids") for item in raw_case_ids]
    if len(set(case_ids)) != len(case_ids):
        raise ValueError("case_set.case_ids must be unique")

    raw_factors = payload.get("factors")
    if not isinstance(raw_factors, list) or not (1 <= len(raw_factors) <= 16):
        raise ValueError("factors must contain 1 to 16 entries")
    factors: list[Payload] = []
    levels_by_factor: dict[str, set[str]] = {}
    for raw_factor in raw_factors:
        if not isinstance(raw_factor, Mapping):
            raise TypeError("factors entries must be objects")
        factor_view = _as_map(raw_factor)
        _reject_unknown_fields(
            factor_view,
            allowed={"factor_id", "levels"},
            field="factor",
        )
        factor_id = _token(factor_view.get("factor_id"), field="factor.factor_id")
        raw_levels = factor_view.get("levels")
        if not isinstance(raw_levels, list) or not (2 <= len(raw_levels) <= 16):
            raise ValueError("factor.levels must contain 2 to 16 levels")
        levels = [_token(item, field="factor.levels") for item in raw_levels]
        if len(set(levels)) != len(levels) or factor_id in levels_by_factor:
            raise ValueError("factor ids and levels must be unique")
        levels_by_factor[factor_id] = set(levels)
        factors.append({"factor_id": factor_id, "levels": levels})

    raw_arms = payload.get("arms")
    if not isinstance(raw_arms, list) or not (2 <= len(raw_arms) <= 32):
        raise ValueError("arms must contain 2 to 32 entries")
    arms: list[Payload] = []
    arm_ids: set[str] = set()
    assignments_seen: set[tuple[tuple[str, str], ...]] = set()
    for raw_arm in raw_arms:
        if not isinstance(raw_arm, Mapping):
            raise TypeError("arms entries must be objects")
        arm_view = _as_map(raw_arm)
        _reject_unknown_fields(
            arm_view,
            allowed={"arm_id", "arm_role", "factor_assignments"},
            field="arm",
        )
        arm_id = _token(arm_view.get("arm_id"), field="arm.arm_id")
        arm_role = _token(arm_view.get("arm_role"), field="arm.arm_role")
        if arm_role not in ARM_ROLES:
            raise ValueError("arm.arm_role is unsupported")
        raw_assignments = arm_view.get("factor_assignments")
        if not isinstance(raw_assignments, Mapping):
            raise TypeError("arm.factor_assignments must be an object")
        if set(raw_assignments) != set(levels_by_factor):
            raise ValueError("every arm must assign every declared factor exactly once")
        assignments = {
            _token(key, field="arm.factor_assignments key"): _token(
                value, field=f"arm.factor_assignments.{key}"
            )
            for key, value in raw_assignments.items()
        }
        if any(
            assignments[factor_id] not in levels
            for factor_id, levels in levels_by_factor.items()
        ):
            raise ValueError("arm factor assignment names an undeclared level")
        assignment_key = tuple(sorted(assignments.items()))
        if arm_id in arm_ids or assignment_key in assignments_seen:
            raise ValueError("arm ids and factor assignments must be unique")
        arm_ids.add(arm_id)
        assignments_seen.add(assignment_key)
        arms.append(
            {
                "arm_id": arm_id,
                "arm_role": arm_role,
                "factor_assignments": dict(sorted(assignments.items())),
            }
        )

    baseline_arm_id = _token(payload.get("baseline_arm_id"), field="baseline_arm_id")
    baseline_arms = [arm for arm in arms if arm["arm_role"] == "baseline"]
    if len(baseline_arms) != 1 or baseline_arms[0]["arm_id"] != baseline_arm_id:
        raise ValueError("manifest must declare exactly one matching baseline arm")

    raw_metrics = payload.get("metrics")
    if not isinstance(raw_metrics, list) or not (1 <= len(raw_metrics) <= 16):
        raise ValueError("metrics must contain 1 to 16 entries")
    metrics: list[Payload] = []
    metric_names: set[str] = set()
    for raw_metric in raw_metrics:
        if not isinstance(raw_metric, Mapping):
            raise TypeError("metrics entries must be objects")
        metric_view = _as_map(raw_metric)
        _reject_unknown_fields(
            metric_view,
            allowed={"metric_name", "role", "unit", "higher_is_better", "binary"},
            field="metric",
        )
        metric_name = _token(metric_view.get("metric_name"), field="metric.metric_name")
        role = _token(metric_view.get("role"), field="metric.role")
        if role not in _METRIC_ROLES:
            raise ValueError("metric.role is unsupported")
        higher_is_better = metric_view.get("higher_is_better")
        binary = metric_view.get("binary", False)
        if not isinstance(higher_is_better, bool) or not isinstance(binary, bool):
            raise TypeError("metric direction and binary flags must be boolean")
        if metric_name in metric_names:
            raise ValueError("metric names must be unique")
        metric_names.add(metric_name)
        metric: Payload = {
            "metric_name": metric_name,
            "role": role,
            "higher_is_better": higher_is_better,
            "binary": binary,
        }
        unit = _optional_token(metric_view.get("unit"), field="metric.unit")
        if unit is not None:
            metric["unit"] = unit
        metrics.append(metric)
    if sum(metric["role"] == "primary" for metric in metrics) != 1:
        raise ValueError("manifest must declare exactly one primary metric")

    raw_revisions = payload.get("source_revisions")
    if (
        not isinstance(raw_revisions, list)
        or not raw_revisions
        or len(raw_revisions) > 16
    ):
        raise ValueError("source_revisions must contain 1 to 16 entries")
    source_revisions: list[dict[str, str]] = []
    revision_components: set[str] = set()
    for raw_revision in raw_revisions:
        if not isinstance(raw_revision, Mapping):
            raise TypeError("source_revisions entries must be objects")
        revision_view = _as_map(raw_revision)
        _reject_unknown_fields(
            revision_view,
            allowed={"component", "revision"},
            field="source_revision",
        )
        component = _token(
            revision_view.get("component"), field="source_revision.component"
        )
        if component in revision_components:
            raise ValueError("source revision components must be unique")
        revision_components.add(component)
        source_revisions.append(
            {
                "component": component,
                "revision": _token(
                    revision_view.get("revision"), field="source_revision.revision"
                ),
            }
        )

    labels = payload.get("labels", {})
    if not isinstance(labels, Mapping) or len(labels) > 8:
        raise TypeError("labels must be a small object")
    normalized_labels = {
        _token(key, field="labels key"): _bounded_text(
            value, field=f"labels.{key}", limit=160
        )
        for key, value in labels.items()
    }

    return {
        "schema_version": BENCHMARK_STUDY_MANIFEST_SCHEMA_VERSION,
        "benchmark_id": _token(payload.get("benchmark_id"), field="benchmark_id"),
        "study_id": _token(payload.get("study_id"), field="study_id"),
        "protocol_id": _token(payload.get("protocol_id"), field="protocol_id"),
        "comparison_protocol_id": _token(
            payload.get("comparison_protocol_id"), field="comparison_protocol_id"
        ),
        "case_set": {
            "case_set_id": _token(
                case_set_view.get("case_set_id"), field="case_set.case_set_id"
            ),
            "case_ids": case_ids,
        },
        "factors": factors,
        "arms": arms,
        "baseline_arm_id": baseline_arm_id,
        "metrics": metrics,
        "source_revisions": source_revisions,
        "labels": dict(sorted(normalized_labels.items())),
        "extension_metadata": _normalize_extension_metadata(
            payload.get("extension_metadata")
        ),
        "privacy_classification": "public_safe",
    }


def _normalize_record_payload(record_kind: str, payload: object) -> Payload:
    if not isinstance(payload, Mapping):
        raise TypeError("upload payload must be an object")
    payload_view = _as_map(payload)
    if record_kind == "study_manifest":
        return normalize_benchmark_study_manifest(payload_view)
    if record_kind == "experiment_board_row":
        return normalize_benchmark_experiment_board_row(payload_view)
    if record_kind == "case_insight_projection":
        return normalize_benchmark_case_insight_projection(payload_view)
    if record_kind == "runtime_observation":
        return _normalize_runtime_observation(payload_view)
    if record_kind == "behavior_finding":
        from .behavior_finding import normalize_benchmark_behavior_finding

        return dict(normalize_benchmark_behavior_finding(payload_view))
    raise ValueError("upload record kind is unsupported")


def build_benchmark_upload_envelope(
    payload: object,
    *,
    record_kind: str,
    producer_id: str,
    producer_version: str,
    benchmark_id: str,
    study_id: str,
    idempotency_key: str,
    observed_at: str,
    source_revision: str,
    supersedes_record_id: object = None,
) -> Payload:
    """Build one digest-bound envelope. No provider or network call occurs."""

    kind = _token(record_kind, field="record_kind")
    if kind not in _RECORD_KINDS:
        raise ValueError("upload record kind is unsupported")
    normalized_payload = _normalize_record_payload(kind, payload)
    benchmark = _token(benchmark_id, field="benchmark_id")
    study = _token(study_id, field="study_id")
    for field in ("benchmark_id", "study_id"):
        if field in normalized_payload and normalized_payload[field] != (
            benchmark if field == "benchmark_id" else study
        ):
            raise ValueError(f"upload envelope {field} does not match payload")
    key = _token(idempotency_key, field="idempotency_key")
    identity = {
        "producer_id": _token(producer_id, field="producer_id"),
        "benchmark_id": benchmark,
        "study_id": study,
        "idempotency_key": key,
    }
    record_id = hashlib.sha256(
        json.dumps(identity, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:24]
    envelope: Payload = {
        "schema_version": BENCHMARK_UPLOAD_ENVELOPE_SCHEMA_VERSION,
        "record_id": record_id,
        "producer_id": identity["producer_id"],
        "producer_version": _token(producer_version, field="producer_version"),
        "benchmark_id": benchmark,
        "study_id": study,
        "record_kind": kind,
        "idempotency_key": key,
        "observed_at": _timestamp(observed_at, field="observed_at"),
        "source_revision": _token(source_revision, field="source_revision"),
        "privacy_classification": "public_safe",
        "payload_digest": _canonical_digest(normalized_payload),
        "payload": normalized_payload,
    }
    supersedes = _optional_token(supersedes_record_id, field="supersedes_record_id")
    if supersedes is not None:
        envelope["supersedes_record_id"] = supersedes
    return envelope


def normalize_benchmark_upload_envelope(
    payload: object,
) -> Payload:
    if not isinstance(payload, Mapping):
        raise TypeError("benchmark upload envelope must be an object")
    view = _as_map(payload)
    _reject_unknown_fields(
        view,
        allowed={
            "schema_version",
            "record_id",
            "producer_id",
            "producer_version",
            "benchmark_id",
            "study_id",
            "record_kind",
            "idempotency_key",
            "observed_at",
            "source_revision",
            "privacy_classification",
            "payload_digest",
            "payload",
            "supersedes_record_id",
        },
        field="upload envelope",
    )
    if view.get("schema_version") != BENCHMARK_UPLOAD_ENVELOPE_SCHEMA_VERSION:
        raise ValueError("benchmark upload envelope schema mismatch")
    if view.get("privacy_classification") != "public_safe":
        raise ValueError("benchmark upload envelope must be public_safe")
    rebuilt = build_benchmark_upload_envelope(
        view.get("payload"),
        record_kind=str(view.get("record_kind") or ""),
        producer_id=str(view.get("producer_id") or ""),
        producer_version=str(view.get("producer_version") or ""),
        benchmark_id=str(view.get("benchmark_id") or ""),
        study_id=str(view.get("study_id") or ""),
        idempotency_key=str(view.get("idempotency_key") or ""),
        observed_at=str(view.get("observed_at") or ""),
        source_revision=str(view.get("source_revision") or ""),
        supersedes_record_id=view.get("supersedes_record_id"),
    )
    if view.get("record_id") != rebuilt["record_id"]:
        raise ValueError("benchmark upload record_id does not match envelope identity")
    digest = str(view.get("payload_digest") or "")
    if not BARE_SHA256_PATTERN.fullmatch(digest) or digest != rebuilt["payload_digest"]:
        raise ValueError("benchmark upload payload digest mismatch")
    return rebuilt


MAX_LOCAL_UPLOAD_STORE_BYTES = 16 * 1024 * 1024


def _resolve_store_path(store_path: str | Path) -> Path:
    raw = os.fspath(store_path)
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError("local upload store path must not be empty")
    try:
        return Path(raw).expanduser()
    except RuntimeError as exc:
        raise ValueError("local upload store path refers to an unknown user home directory") from exc


def _read_jsonl_objects(path: Path) -> list[Payload]:
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
    try:
        descriptor = os.open(path, flags)
    except FileNotFoundError:
        try:
            os.lstat(path)
        except FileNotFoundError:
            return []
        raise ValueError("local upload store is a dangling symlink") from None
    try:
        st = os.fstat(descriptor)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("local upload store must be a regular file")
        if st.st_size > MAX_LOCAL_UPLOAD_STORE_BYTES:
            raise ValueError("local upload store exceeds maximum size")
        chunks: list[bytes] = []
        total = 0
        while True:
            chunk = os.read(descriptor, min(65536, MAX_LOCAL_UPLOAD_STORE_BYTES - total + 1))
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_LOCAL_UPLOAD_STORE_BYTES:
                raise ValueError("local upload store exceeds maximum size")
            chunks.append(chunk)
    finally:
        os.close(descriptor)
    decoded = b"".join(chunks).decode("utf-8-sig")
    rows: list[Payload] = []
    for index, line in enumerate(decoded.split("\n"), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid local upload JSONL row {index}") from exc
        if not isinstance(row, dict):
            raise TypeError(f"invalid local upload JSONL row {index}")
        rows.append(_as_map(row))
    return rows


def read_benchmark_local_upload_records(
    store_path: str | Path,
) -> list[Payload]:
    records: list[Payload] = []
    for row in _read_jsonl_objects(_resolve_store_path(store_path)):
        _reject_unknown_fields(
            row,
            allowed={"schema_version", "provider_revision", "envelope"},
            field="local upload record",
        )
        if row.get("schema_version") != BENCHMARK_LOCAL_UPLOAD_RECORD_SCHEMA_VERSION:
            raise ValueError("local upload record schema mismatch")
        revision = row.get("provider_revision")
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
            raise ValueError("local upload provider_revision must be positive")
        records.append(
            {
                "schema_version": BENCHMARK_LOCAL_UPLOAD_RECORD_SCHEMA_VERSION,
                "provider_revision": revision,
                "envelope": normalize_benchmark_upload_envelope(row.get("envelope")),
            }
        )
    if [_as_int(row["provider_revision"]) for row in records] != list(
        range(1, len(records) + 1)
    ):
        raise ValueError("local upload provider revisions must be contiguous")
    return records


def _validate_supersession(
    envelope: PayloadView, records: Sequence[PayloadView]
) -> None:
    validate_upload_supersession(
        envelope,
        records,
        active_envelopes_fn=_active_envelopes,
    )


def _receipt(
    envelope: PayloadView, *, revision: int, disposition: str, wrote: bool
) -> Payload:
    return {
        "ok": True,
        "schema_version": BENCHMARK_UPLOAD_READBACK_RECEIPT_SCHEMA_VERSION,
        "provider_id": "local_simulation",
        "record_id": envelope["record_id"],
        "payload_digest": envelope["payload_digest"],
        "provider_revision": revision,
        "disposition": disposition,
        "write_performed": wrote,
        "external_write_performed": False,
        "network_access_performed": False,
        "path_recorded": False,
    }


def _resolve_upload_candidate(
    path: Path, normalized: PayloadView
) -> tuple[list[Payload], Payload | None]:
    records = read_benchmark_local_upload_records(path)
    existing = next(
        (
            row
            for row in records
            if _as_map(row.get("envelope")).get("record_id") == normalized["record_id"]
        ),
        None,
    )
    if existing is not None:
        stored = _as_map(existing["envelope"])
        if (
            stored["record_kind"] != normalized["record_kind"]
            or stored["payload_digest"] != normalized["payload_digest"]
        ):
            raise ValueError("idempotency key was reused with different content")
        return records, _receipt(
            stored,
            revision=_as_int(existing["provider_revision"]),
            disposition="replayed",
            wrote=False,
        )
    _validate_supersession(normalized, records)
    return records, None


def simulate_benchmark_upload(
    store_path: str | Path,
    envelope: PayloadView,
    *,
    execute: bool = False,
) -> Payload:
    """Preview or append to an explicit local JSONL provider simulation."""

    normalized = normalize_benchmark_upload_envelope(envelope)
    path = _resolve_store_path(store_path)
    if not execute:
        records, replay = _resolve_upload_candidate(path, normalized)
        return replay or _receipt(
            normalized,
            revision=len(records) + 1,
            disposition="preview_accepted",
            wrote=False,
        )

    path.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_file_lock(path):
        records, replay = _resolve_upload_candidate(path, normalized)
        if replay is not None:
            return replay
        revision = len(records) + 1
        record: Payload = {
            "schema_version": BENCHMARK_LOCAL_UPLOAD_RECORD_SCHEMA_VERSION,
            "provider_revision": revision,
            "envelope": normalized,
        }
        rows = [*records, record]
        serialized = "".join(
            json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n" for row in rows
        ).encode("utf-8")
        if len(serialized) > MAX_LOCAL_UPLOAD_STORE_BYTES:
            raise ValueError("local upload store would exceed maximum size")
        temporary_name: str | None = None
        try:
            with tempfile.NamedTemporaryFile(
                "wb",
                dir=path.parent,
                prefix=f"{path.name}.",
                suffix=".tmp",
                delete=False,
            ) as temporary:
                temporary_name = temporary.name
                temporary.write(serialized)
                temporary.flush()
                os.fsync(temporary.fileno())
            os.replace(temporary_name, path)
            temporary_name = None
        finally:
            if temporary_name is not None:
                Path(temporary_name).unlink(missing_ok=True)
    return _receipt(
        normalized,
        revision=revision,
        disposition="accepted",
        wrote=True,
    )


def read_benchmark_upload_receipt(
    store_path: str | Path, *, record_id: str
) -> Payload:
    requested = _token(record_id, field="record_id")
    records = read_benchmark_local_upload_records(store_path)
    selected = next(
        (
            row
            for row in records
            if _as_map(row.get("envelope")).get("record_id") == requested
        ),
        None,
    )
    if selected is None:
        raise ValueError("benchmark upload record was not found")
    selected_envelope = _as_map(selected["envelope"])
    superseded_by = next(
        (
            str(_as_map(row.get("envelope")).get("record_id") or "")
            for row in records
            if _as_map(row.get("envelope")).get("supersedes_record_id") == requested
        ),
        None,
    )
    receipt = _receipt(
        selected_envelope,
        revision=_as_int(selected["provider_revision"]),
        disposition="readback_verified",
        wrote=False,
    )
    receipt["superseded"] = superseded_by is not None
    if superseded_by is not None:
        receipt["superseded_by"] = superseded_by
    return receipt


def _active_envelopes(records: Iterable[PayloadView]) -> list[Payload]:
    normalized = [
        normalize_benchmark_upload_envelope(
            row.get("envelope") if "envelope" in row else row
        )
        for row in records
    ]
    superseded = {
        envelope["supersedes_record_id"]
        for envelope in normalized
        if envelope.get("supersedes_record_id")
    }
    return [
        envelope for envelope in normalized if envelope["record_id"] not in superseded
    ]


def build_benchmark_study_dashboard(
    manifest: PayloadView,
    records: Iterable[PayloadView],
    *,
    four_arm_contract: PayloadView | None = None,
) -> Payload:
    """Derive a read-only data packet from one manifest and uploaded records."""

    study = normalize_benchmark_study_manifest(manifest)
    if four_arm_contract is not None:
        _validate_four_arm_manifest_alignment(study, four_arm_contract)
    envelopes = [
        envelope
        for envelope in _active_envelopes(records)
        if envelope["benchmark_id"] == study["benchmark_id"]
        and envelope["study_id"] == study["study_id"]
    ]
    validate_study_uploaded_manifests(envelopes, study)
    board_envelopes = [
        envelope
        for envelope in envelopes
        if envelope["record_kind"] == "experiment_board_row"
    ]
    board_rows = [_as_map(envelope["payload"]) for envelope in board_envelopes]
    board_provenance = {
        experiment_run_key(_as_map(envelope["payload"])): {
            key: envelope[key]
            for key in (
                "record_id",
                "producer_id",
                "producer_version",
                "observed_at",
                "source_revision",
                "payload_digest",
            )
        }
        for envelope in board_envelopes
    }
    case_set = _as_map(study["case_set"])
    raw_case_ids = case_set.get("case_ids")
    declared_case_ids = [
        str(cid) for cid in (raw_case_ids if isinstance(raw_case_ids, list) else [])
    ]
    declared_cases = set(declared_case_ids)
    arms_by_id = {str(arm["arm_id"]): arm for arm in _as_map_list(study["arms"])}
    study_metrics = _as_map_list(study["metrics"])
    metric_by_name = {str(metric["metric_name"]): metric for metric in study_metrics}
    primary_metric = next(
        str(metric["metric_name"])
        for metric in study_metrics
        if metric["role"] == "primary"
    )
    validate_study_board_rows_against_manifest(
        board_rows,
        study=study,
        declared_cases=declared_cases,
        arms_by_id=arms_by_id,
        metric_by_name=metric_by_name,
        primary_metric=primary_metric,
    )

    insight_envelopes = [
        envelope
        for envelope in envelopes
        if envelope["record_kind"] == "case_insight_projection"
    ]
    insights = validate_study_insights_against_manifest(
        insight_envelopes,
        active_envelopes=envelopes,
        declared_cases=declared_cases,
    )
    runtime_observations = [
        _as_map(envelope["payload"])
        for envelope in envelopes
        if envelope["record_kind"] == "runtime_observation"
    ]
    board = build_benchmark_experiment_board(
        board_rows,
        benchmark_id=str(study["benchmark_id"]),
        study_id=str(study["study_id"]),
        four_arm_contract=four_arm_contract,
    )
    board_run_rows = _as_map_list(board.get("runs"))
    board_comparison_rows = _as_map_list(board.get("comparisons"))
    board_contrast_rows = _as_map_list(board.get("factorial_contrasts"))

    selected, ambiguous_cells = select_score_countable_cells(board_run_rows)
    arm_details = build_study_arm_details(
        arms_by_id=arms_by_id,
        metric_by_name=metric_by_name,
        declared_cases=declared_cases,
        board_run_rows=board_run_rows,
        selected=selected,
        insights=insights,
    )
    countable_comparisons = [
        comparison
        for comparison in board_comparison_rows
        if comparison["matched_pair_countable"]
    ]
    case_matrix, complete_design_case_count = build_study_case_matrix(
        declared_case_ids=declared_case_ids,
        arms_by_id=arms_by_id,
        selected=selected,
        insights=insights,
        countable_comparisons=countable_comparisons,
        primary_metric=primary_metric,
    )
    contrast_summary = build_study_contrast_summary(
        arms_by_id=arms_by_id,
        metric_by_name=metric_by_name,
        countable_comparisons=countable_comparisons,
        primary_metric=primary_metric,
    )

    intended_cells = len(declared_cases) * len(arms_by_id)
    selected_count = len(selected)
    runtime_counts = _sorted_value_counts(
        str(item["classification"]) for item in runtime_observations
    )
    return {
        "ok": True,
        "schema_version": BENCHMARK_STUDY_DASHBOARD_SCHEMA_VERSION,
        "benchmark_id": study["benchmark_id"],
        "study_id": study["study_id"],
        "design": {
            "protocol_id": study["protocol_id"],
            "comparison_protocol_id": study["comparison_protocol_id"],
            "case_set": study["case_set"],
            "factors": study["factors"],
            "baseline_arm_id": study["baseline_arm_id"],
            "metric_catalog": study["metrics"],
            "source_revisions": study["source_revisions"],
            "labels": study["labels"],
            "extension_metadata": study["extension_metadata"],
        },
        "status": "complete" if selected_count == intended_cells else "provisional",
        "campaign": {
            "intended_case_count": len(declared_cases),
            "intended_arm_count": len(arms_by_id),
            "intended_cell_denominator": intended_cells,
            "selected_score_countable_cell_count": selected_count,
            "selected_score_countable_coverage_rate": selected_count / intended_cells,
            "complete_declared_design_case_count": complete_design_case_count,
            "ambiguous_score_countable_cell_count": ambiguous_cells,
            "in_flight_run_count": sum(
                row["status"] == "running" for row in board_run_rows
            ),
            "matched_pair_countable_count": len(countable_comparisons),
            "factorial_contrast_count": len(board_contrast_rows),
            "factorial_contrast_countable_count": sum(
                bool(item["factorial_contrast_countable"])
                for item in board_contrast_rows
            ),
            "runtime_observation_count": len(runtime_observations),
            "runtime_classification_counts": runtime_counts,
        },
        "arms": arm_details,
        "contrasts": contrast_summary,
        "factorial_contrasts": board_contrast_rows,
        "cases": case_matrix,
        "runs": [
            {
                **row,
                "redacted_insight": insights.get(experiment_run_key(row)),
                "upload_provenance": board_provenance[experiment_run_key(row)],
            }
            for row in board_run_rows
        ],
        "authority": {
            "score_source": BENCHMARK_EXPERIMENT_BOARD_ROW_SCHEMA_VERSION,
            "matched_comparison_source": board["schema_version"],
            "factorial_comparison_source": (
                board_contrast_rows[0]["schema_version"]
                if board_contrast_rows
                else None
            ),
            "manifest_changes_scores": False,
            "dashboard_is_execution_authority": False,
        },
        "public_boundary": {
            "raw_task_recorded": False,
            "raw_trajectory_recorded": False,
            "hidden_evaluation_recorded": False,
            "raw_verifier_output_recorded": False,
            "credentials_recorded": False,
            "local_paths_recorded": False,
        },
        "write_performed": False,
        "network_access_performed": False,
    }
