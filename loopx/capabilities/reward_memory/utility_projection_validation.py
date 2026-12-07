"""Readback validation rules for the Reward Memory utility projection.

The reducer owns observation grouping and utility calculation.  This module
owns the structural and semantic checks applied when a public projection is
read back, keeping the two bounded responsibilities independently reviewable.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime
from pathlib import PurePosixPath, PureWindowsPath
from typing import TypedDict

from .memory_utility import (
    ATTRIBUTION_LEVELS,
    EVIDENCE_BASES,
    UTILITY_LABELS,
    _SCOPE_FIELDS,
    validate_reward_memory_utility_observation,
)


MEMORY_UTILITY_PROJECTION_SCHEMA_VERSION = "memory_utility_projection_v0"
MEMORY_UTILITY_REDUCER_VERSION = "memory_utility_reducer_v0"

UTILITY_MIN = -1.0
UTILITY_MAX = 1.0
MAX_PROJECTION_SUBJECTS = 128
MAX_PROJECTION_HISTORY = 256
MAX_PROJECTION_REJECTIONS = 64
MAX_PROJECTION_OBSERVATIONS = 1024
MAX_CONFLICT_FINGERPRINTS = 16
MAX_REVIEW_REASON_CODES = 12
MAX_HISTORY_EVIDENCE_REFS = 16

_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,199}$")
_MEMORY_DIGEST_RE = re.compile(r"^(?:[0-9a-f]{16}|sha256:[0-9a-f]{64})$")
_OBSERVATION_ID_RE = re.compile(r"^muo_[0-9a-f]{64}$")
_CONFLICT_FINGERPRINT_RE = re.compile(r"^muof_[0-9a-f]{64}$")
_EVIDENCE_ORDER = (
    "insufficient",
    "evaluator_inference",
    "deterministic_effect",
    "controlled_replay",
    "owner_correction",
)
_EVIDENCE_RANK = {name: index for index, name in enumerate(_EVIDENCE_ORDER)}
_LABEL_DIRECTIONS = {"helpful": 1.0, "harmful": -1.0, "neutral": 0.0}
_UTILITY_LABEL_ORDER = ("helpful", "harmful", "neutral", "unknown")
_PROJECTION_STATUSES = frozenset({"ready", "empty", "review_required", "rejected"})
_REVIEW_STATES = frozenset({"none", "attenuation_proposed", "conflict", "unresolved_attribution"})
_REVIEW_ACTIONS = frozenset({"none", "attenuate_or_review", "manual_review", "collect_attribution"})
_PROJECTION_BOOL_FIELDS = (
    "ok", "projection_ready", "observation_history_truncated", "read_only",
)
_PROJECTION_FALSE_FIELDS = (
    "grants_new_action_authority", "provider_write_performed",
    "external_writes_performed", "raw_content_captured",
)
_PROJECTION_COUNT_FIELDS = (
    "accepted_observation_count", "duplicate_observation_count",
    "conflicting_observation_count", "rejected_observation_count",
    "lineage_observation_count", "subject_count", "item_subject_count",
    "set_subject_count", "unresolved_lineage_count",
)
_REJECTED_ZERO_COUNT_FIELDS = tuple(
    key for key in _PROJECTION_COUNT_FIELDS if key != "rejected_observation_count"
)
_PROJECTION_FIELDS = frozenset({
    "schema_version", "status", "reducer_version", "reducer_identity", "scope",
    "retrieval_snapshot_ref", "policy_snapshot_ref", "last_observed_at",
    "last_observation_id", "subjects", "observation_history", "rejections",
    "review_proposals", *_PROJECTION_BOOL_FIELDS, *_PROJECTION_FALSE_FIELDS,
    *_PROJECTION_COUNT_FIELDS,
})
_SUBJECT_PARITY_FIELDS = (
    "utility_estimate", "effective_utility_label", "effective_evidence_basis",
    "confidence", "uncertainty", "support", "evidence_strength",
    "evidence_label_summary", "observation_count", "review",
)
_CONFLICT_REJECTION_FIELDS = frozenset({
    "observation_id", "reason_codes", "delivery_count", "delivery_fingerprints",
    "delivery_fingerprints_truncated", "quarantine_proposed",
    "automatic_deletion", "action_authority_granted",
})
_REVIEW_PROPOSAL_FIELDS = frozenset({
    "subject_id", "attribution_level", "memory_ref_digests", "state",
    "proposed_action", "reason_codes", "quarantine_proposed",
    "automatic_deletion", "action_authority_granted",
})


class _ReducerContext(TypedDict):
    scope: dict[str, str]
    retrieval_snapshot_ref: str
    policy_snapshot_ref: str
    reducer_version: str


class _EvidenceSummaryEntry(TypedDict):
    evidence_basis: str
    utility_label: str
    observation_count: int
    combined_confidence: float


def _object(value: object, label: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{label} must be an object")
    return value


def _enum(value: object, allowed: frozenset[str], label: str) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise ValueError(f"{label} is invalid")
    return value


def _exact_fields(value: Mapping[str, object], expected: frozenset[str], label: str) -> None:
    keys = set(value)
    if any(not isinstance(key, str) for key in keys):
        raise ValueError(f"{label} fields must be strings")
    if keys != expected:
        missing, unknown = sorted(expected - keys), sorted(keys - expected)
        raise ValueError(f"{label} has invalid fields: missing={missing}, unknown={unknown}")


def _non_negative_int(value: object, label: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{label} must be a non-negative integer")
    return value


def _str_list(value: object, label: str) -> list[str]:
    if isinstance(value, (str, bytes, bytearray)) or not isinstance(value, Sequence):
        raise ValueError(f"{label} must be a list of strings")
    result: list[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ValueError(f"{label} must be a list of strings")
        result.append(item)
    return result


def _assert_canonical_list(result: list[str], raw: list[object], label: str) -> list[str]:
    if result != raw or result != sorted(result) or len(set(result)) != len(result):
        raise ValueError(f"{label} must be sorted, unique, and canonical")
    return result


def _ref(value: object, label: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"{label} must be an opaque public-safe reference")
    result = value.strip()
    if (
        result != value
        or not _REF_RE.fullmatch(result)
        or "://" in result
        or PurePosixPath(result).is_absolute()
        or PureWindowsPath(result).is_absolute()
    ):
        raise ValueError(f"{label} must be an opaque public-safe reference")
    return result


def _observation_ref(value: object, label: str) -> str:
    result = _ref(value, label)
    if not _OBSERVATION_ID_RE.fullmatch(result):
        raise ValueError(f"{label} must be a canonical observation id")
    return result


def _memory_digests(value: object, label: str) -> list[str]:
    if not isinstance(value, list) or not value or len(value) > 16:
        raise ValueError(f"{label} must contain between 1 and 16 memory digests")
    result: list[str] = []
    for item in value:
        digest = _ref(item, label)
        if not _MEMORY_DIGEST_RE.fullmatch(digest):
            raise ValueError(f"{label} must contain canonical memory digests")
        result.append(digest)
    return _assert_canonical_list(result, value, label)


def _opaque_refs(value: object, label: str, *, maximum: int, minimum: int = 0) -> list[str]:
    if not isinstance(value, list) or not minimum <= len(value) <= maximum:
        raise ValueError(f"{label} must contain between {minimum} and {maximum} opaque references")
    return _assert_canonical_list([_ref(item, f"{label}[]") for item in value], value, label)


def _scope(value: object, label: str = "scope") -> dict[str, str]:
    raw = _object(value, label)
    _exact_fields(raw, _SCOPE_FIELDS, label)
    return {key: _ref(raw.get(key), f"{label}.{key}") for key in sorted(_SCOPE_FIELDS)}


def _timestamp(value: object, label: str) -> str:
    if not isinstance(value, str) or value.strip() != value:
        raise ValueError(f"{label} must be an ISO timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{label} must be an ISO timestamp") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{label} must include a timezone")
    return value


def _bounded(value: float, lower: float, upper: float) -> float:
    return round(min(upper, max(lower, value)), 6)


def _finite_float(value: object, label: str) -> float:
    """Convert a projection number without allowing overflow to escape validation."""

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{label} must be a finite number")
    try:
        result = float(value)
    except (OverflowError, TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be a finite number") from exc
    if not math.isfinite(result):
        raise ValueError(f"{label} must be a finite number")
    return result


def _validate_subject(subject: Mapping[str, object], index: int, seen_subject_ids: set[str]) -> None:
    expected = frozenset({
        "subject_id", "attribution_level", "memory_ref_digests", "utility_estimate",
        "utility_bounds", "effective_utility_label", "effective_evidence_basis",
        "confidence", "uncertainty", "support", "evidence_strength",
        "evidence_label_summary", "observation_count", "last_observed_at",
        "last_observation_id", "review", "read_only", "automatic_deletion",
        "action_authority_granted",
    })
    label = f"projection.subjects[{index}]"
    _exact_fields(subject, expected, label)
    subject_id = _ref(subject["subject_id"], f"{label}.subject_id")
    if subject_id in seen_subject_ids:
        raise ValueError("projection subjects must be unique")
    seen_subject_ids.add(subject_id)
    level = _enum(subject["attribution_level"], ATTRIBUTION_LEVELS, f"{label}.attribution_level")
    digests = _memory_digests(subject["memory_ref_digests"], f"{label}.memory_ref_digests")
    if level == "item" and len(digests) != 1:
        raise ValueError(f"{label}.item attribution must contain one digest")
    try:
        utility_value = _finite_float(subject["utility_estimate"], f"{label}.utility_estimate")
        confidence_value = _finite_float(subject["confidence"], f"{label}.confidence")
        uncertainty_value = _finite_float(subject["uncertainty"], f"{label}.uncertainty")
    except ValueError:
        raise ValueError(f"{label} numeric fields are invalid")
    if not UTILITY_MIN <= utility_value <= UTILITY_MAX:
        raise ValueError(f"{label}.utility_estimate is out of bounds")
    if not 0.0 <= confidence_value <= 1.0 or not 0.0 <= uncertainty_value <= 1.0:
        raise ValueError(f"{label} confidence is out of bounds")
    effective_label = _enum(subject["effective_utility_label"], UTILITY_LABELS, f"{label}.effective_utility_label")
    effective_basis = _enum(subject["effective_evidence_basis"], EVIDENCE_BASES, f"{label}.effective_evidence_basis")
    bounds = _object(subject["utility_bounds"], f"{label}.utility_bounds")
    _exact_fields(bounds, frozenset({"min", "max"}), f"{label}.utility_bounds")
    if bounds["min"] != UTILITY_MIN or bounds["max"] != UTILITY_MAX:
        raise ValueError(f"{label}.utility_bounds are invalid")
    support = _counts(subject["support"], ("helpful", "harmful", "neutral", "unknown"), f"{label}.support")
    evidence_strength = _counts(subject["evidence_strength"], _EVIDENCE_ORDER, f"{label}.evidence_strength")
    evidence_label_summary = _validate_evidence_label_summary(
        subject["evidence_label_summary"], f"{label}.evidence_label_summary"
    )
    count = subject["observation_count"]
    if isinstance(count, bool) or not isinstance(count, int) or count < 1:
        raise ValueError(f"{label}.observation_count is invalid")
    if sum(support.values()) != count:
        raise ValueError(f"{label}.support does not match observation_count")
    if sum(evidence_strength.values()) != count:
        raise ValueError(f"{label}.evidence_strength does not match observation_count")
    summary_support = {utility_label: 0 for utility_label in UTILITY_LABELS}
    summary_evidence = {basis: 0 for basis in EVIDENCE_BASES}
    for (basis, utility_label), entry in evidence_label_summary.items():
        summary_support[utility_label] += entry["observation_count"]
        summary_evidence[basis] += entry["observation_count"]
    if summary_support != support:
        raise ValueError(f"{label}.evidence_label_summary does not match support")
    if summary_evidence != evidence_strength:
        raise ValueError(f"{label}.evidence_label_summary does not match evidence_strength")
    if evidence_strength[effective_basis] < 1:
        raise ValueError(f"{label}.effective_evidence_basis has no supporting observation")
    expected_utility = {
        "helpful": _bounded(confidence_value, UTILITY_MIN, UTILITY_MAX),
        "harmful": _bounded(-confidence_value, UTILITY_MIN, UTILITY_MAX),
        "neutral": 0.0,
        "unknown": 0.0,
    }[effective_label]
    if utility_value != expected_utility:
        raise ValueError(f"{label}.utility_estimate is inconsistent with label")
    if uncertainty_value != _bounded(1.0 - confidence_value, 0.0, 1.0):
        raise ValueError(f"{label}.uncertainty is inconsistent with confidence")
    _timestamp(subject["last_observed_at"], f"{label}.last_observed_at")
    _observation_ref(subject["last_observation_id"], f"{label}.last_observation_id")
    review = _object(subject["review"], f"{label}.review")
    review_state, review_action, _ = _validate_review(review, f"{label}.review")
    known_count = sum(support[key] for key in ("helpful", "harmful", "neutral"))
    if level == "none":
        expected_review = ("unresolved_attribution", "collect_attribution")
    elif effective_label == "harmful":
        expected_review = ("attenuation_proposed", "attenuate_or_review")
    elif effective_label == "unknown" and known_count:
        expected_review = ("conflict", "manual_review")
    else:
        expected_review = ("none", "none")
    if (review_state, review_action) != expected_review:
        raise ValueError(f"{label}.review is inconsistent with effective utility")
    if (
        subject["read_only"] is not True
        or subject["automatic_deletion"] is not False
        or subject["action_authority_granted"] is not False
    ):
        raise ValueError(f"{label} boundary is invalid")


def _validate_aggregate_subject_semantics(subject: Mapping[str, object], label: str) -> None:
    """Validate subject facts that remain derivable after history truncation."""

    evidence_strength_raw = _object(subject["evidence_strength"], f"{label}.evidence_strength")
    evidence_strength = {
        str(basis): _non_negative_int(count, f"{label}.evidence_strength.{basis}")
        for basis, count in evidence_strength_raw.items()
    }
    strongest_basis = max(
        (basis for basis, count in evidence_strength.items() if count),
        key=lambda basis: (_EVIDENCE_RANK[basis], basis),
    )
    if subject["effective_evidence_basis"] != strongest_basis:
        raise ValueError(f"{label}.effective_evidence_basis is inconsistent")

    summary = _validate_evidence_label_summary(
        subject["evidence_label_summary"], f"{label}.evidence_label_summary"
    )
    strongest_labels = {
        utility_label for basis, utility_label in summary if basis == strongest_basis
    }
    directional = strongest_labels & set(_LABEL_DIRECTIONS)
    has_lower_direction = any(
        utility_label in _LABEL_DIRECTIONS
        and _EVIDENCE_RANK[basis] < _EVIDENCE_RANK[strongest_basis]
        for basis, utility_label in summary
    )

    expected_label: str
    expected_confidence: float
    expected_review: tuple[str, str, list[str]]
    if subject["attribution_level"] == "none":
        expected_label, expected_confidence = "unknown", 0.0
        expected_review = ("unresolved_attribution", "collect_attribution", ["attribution_not_established"])
    elif "unknown" in strongest_labels:
        expected_label, expected_confidence = "unknown", 0.0
        reasons: list[str] = []
        if directional or has_lower_direction:
            reasons.append("strongest_evidence_unknown")
        if len(directional) > 1:
            reasons.append("same_evidence_tier_conflict")
        expected_review = (
            "conflict" if reasons else "none",
            "manual_review" if reasons else "none",
            sorted(reasons),
        )
    elif len(directional) != 1:
        expected_label, expected_confidence = "unknown", 0.0
        expected_review = ("conflict", "manual_review", ["same_evidence_tier_conflict"])
    else:
        expected_label = next(iter(directional))
        expected_confidence = summary[(strongest_basis, expected_label)]["combined_confidence"]
        expected_review = (
            "attenuation_proposed" if expected_label == "harmful" else "none",
            "attenuate_or_review" if expected_label == "harmful" else "none",
            ["negative_utility_requires_review"] if expected_label == "harmful" else [],
        )

    review = _object(subject["review"], f"{label}.review")
    observed_review = (review["state"], review["proposed_action"], review["reason_codes"])
    observed_label = subject["effective_utility_label"]
    if (
        isinstance(observed_label, str)
        and observed_label in _LABEL_DIRECTIONS
        and (strongest_basis, observed_label) not in summary
    ):
        raise ValueError(
            f"{label}.effective_utility_label has no supporting observation "
            "in the strongest-tier joint evidence summary"
        )
    if (
        observed_label != expected_label
        or subject["confidence"] != expected_confidence
        or observed_review != expected_review
    ):
        raise ValueError(f"{label} is inconsistent with joint evidence summary")


def _validate_evidence_label_summary(
    value: object, label: str
) -> dict[tuple[str, str], _EvidenceSummaryEntry]:
    if not isinstance(value, list) or not 1 <= len(value) <= (
        len(EVIDENCE_BASES) * len(UTILITY_LABELS)
    ):
        raise ValueError(f"{label} must be a bounded non-empty list")
    result: dict[tuple[str, str], _EvidenceSummaryEntry] = {}
    for index, item_value in enumerate(value):
        item_label = f"{label}[{index}]"
        item = _object(item_value, item_label)
        _exact_fields(
            item,
            frozenset({"evidence_basis", "utility_label", "observation_count", "combined_confidence"}),
            item_label,
        )
        basis = _enum(item["evidence_basis"], EVIDENCE_BASES, f"{item_label}.evidence_basis")
        utility_label = _enum(item["utility_label"], UTILITY_LABELS, f"{item_label}.utility_label")
        count = item["observation_count"]
        if isinstance(count, bool) or not isinstance(count, int) or count < 1:
            raise ValueError(f"{item_label}.observation_count is invalid")
        confidence = _finite_float(item["combined_confidence"], f"{item_label}.combined_confidence")
        if not 0.0 <= confidence <= 1.0:
            raise ValueError(f"{item_label}.combined_confidence is out of bounds")
        key = (basis, utility_label)
        if key in result:
            raise ValueError(f"{label} contains a duplicate evidence-label pair")
        result[key] = {
            "evidence_basis": basis,
            "utility_label": utility_label,
            "observation_count": count,
            "combined_confidence": confidence,
        }
    expected_order = sorted(
        result,
        key=lambda item: (_EVIDENCE_RANK[item[0]], _UTILITY_LABEL_ORDER.index(item[1])),
    )
    if list(result) != expected_order:
        raise ValueError(f"{label} is not canonically ordered")
    return result


def _counts(value: object, keys: Sequence[str], label: str) -> dict[str, int]:
    mapping = _object(value, label)
    _exact_fields(mapping, frozenset(keys), label)
    result: dict[str, int] = {}
    for key in keys:
        count = mapping[key]
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ValueError(f"{label}.{key} must be a non-negative integer")
        result[key] = count
    return result


def _validate_review(value: Mapping[str, object], label: str) -> tuple[str, str, list[str]]:
    _exact_fields(
        value,
        frozenset({
            "state", "proposed_action", "reason_codes",
            "quarantine_proposed", "automatic_deletion", "action_authority_granted",
        }),
        label,
    )
    state = _enum(value["state"], _REVIEW_STATES, f"{label}.state")
    proposed_action = _enum(value["proposed_action"], _REVIEW_ACTIONS, f"{label}.proposed_action")
    reason_codes = _opaque_refs(value["reason_codes"], f"{label}.reason_codes", maximum=MAX_REVIEW_REASON_CODES)
    if (state != "none") != bool(reason_codes):
        raise ValueError(f"{label}.reason_codes are inconsistent with state")
    if not isinstance(value["quarantine_proposed"], bool):
        raise ValueError(f"{label}.quarantine_proposed is invalid")
    if value["quarantine_proposed"] != (state == "conflict"):
        raise ValueError(f"{label}.quarantine_proposed is inconsistent")
    if value["automatic_deletion"] is not False or value["action_authority_granted"] is not False:
        raise ValueError(f"{label} boundary is invalid")
    return state, proposed_action, reason_codes


def _validate_history_entry(value: object, index: int) -> None:
    entry = _object(value, f"projection.observation_history[{index}]")
    expected = frozenset({
        "observation_id", "observation_fingerprint", "subject_id", "application_receipt_id",
        "outcome_ref", "memory_ref_digests", "attribution_level", "utility_label",
        "evidence_basis", "confidence", "reason_codes", "evidence_refs",
        "evaluator_ref", "evaluation_version", "created_at",
    })
    _exact_fields(entry, expected, f"projection.observation_history[{index}]")
    for key in (
        "observation_id", "subject_id", "application_receipt_id",
        "outcome_ref", "evaluator_ref", "evaluation_version",
    ):
        if key == "observation_id":
            _observation_ref(entry[key], f"history.{key}")
        else:
            _ref(entry[key], f"history.{key}")
    fingerprint = entry["observation_fingerprint"]
    if not isinstance(fingerprint, str) or not re.fullmatch(r"muof_[0-9a-f]{64}", fingerprint):
        raise ValueError("history.observation_fingerprint is invalid")
    _memory_digests(entry["memory_ref_digests"], "history.memory_ref_digests")
    _enum(entry["attribution_level"], ATTRIBUTION_LEVELS, "history attribution_level")
    _enum(entry["utility_label"], UTILITY_LABELS, "history utility_label")
    _enum(entry["evidence_basis"], EVIDENCE_BASES, "history evidence_basis")
    _opaque_refs(entry["reason_codes"], "history.reason_codes", maximum=MAX_REVIEW_REASON_CODES)
    _opaque_refs(entry["evidence_refs"], "history.evidence_refs", maximum=MAX_HISTORY_EVIDENCE_REFS)
    try:
        confidence_value = _finite_float(entry["confidence"], "history.confidence")
    except ValueError:
        raise ValueError("history confidence is invalid")
    if not 0.0 <= confidence_value <= 1.0:
        raise ValueError("history confidence is invalid")
    _timestamp(entry["created_at"], "history.created_at")


def _observation_from_history(entry: Mapping[str, object], context: _ReducerContext) -> dict[str, object]:
    """Rebuild the canonical observation fields retained in projection history."""

    normalized = validate_reward_memory_utility_observation({
        "schema_version": "memory_utility_observation_v0",
        "observation_id": entry["observation_id"],
        "scope": dict(context["scope"]),
        "application_receipt_id": entry["application_receipt_id"],
        "memory_ref_digests": _str_list(entry["memory_ref_digests"], "memory_ref_digests"),
        "retrieval_snapshot_ref": context["retrieval_snapshot_ref"],
        "policy_snapshot_ref": context["policy_snapshot_ref"],
        "outcome_ref": entry["outcome_ref"],
        "utility_label": entry["utility_label"],
        "attribution_level": entry["attribution_level"],
        "evidence_basis": entry["evidence_basis"],
        "confidence": entry["confidence"],
        "reason_codes": _str_list(entry["reason_codes"], "reason_codes"),
        "evidence_refs": _str_list(entry["evidence_refs"], "evidence_refs"),
        "evaluator_ref": entry["evaluator_ref"],
        "evaluation_version": entry["evaluation_version"],
        "created_at": entry["created_at"],
        "grants_new_action_authority": False,
        "provider_write_performed": False,
        "external_writes_performed": False,
        "raw_content_captured": False,
    })
    if not isinstance(normalized, Mapping):
        raise ValueError("history observation did not normalize to an object")
    return {str(key): value for key, value in normalized.items()}


def _validate_projection_header(raw: Mapping[str, object]) -> tuple[str, _ReducerContext, dict[str, int]]:
    from .utility_reducer import _normalized_context, reward_memory_utility_reducer_identity

    _exact_fields(raw, _PROJECTION_FIELDS, "projection")
    if raw.get("schema_version") != MEMORY_UTILITY_PROJECTION_SCHEMA_VERSION:
        raise ValueError("projection.schema_version mismatch")
    status = _enum(raw.get("status"), _PROJECTION_STATUSES, "projection.status")
    for key in _PROJECTION_BOOL_FIELDS:
        if not isinstance(raw.get(key), bool):
            raise ValueError(f"projection.{key} must be a boolean")
    if raw["read_only"] is not True:
        raise ValueError("projection.read_only must be true")
    for key in _PROJECTION_FALSE_FIELDS:
        if raw.get(key) is not False:
            raise ValueError(f"projection.{key} must be false")
    context = _normalized_context(
        scope=raw.get("scope"),
        retrieval_snapshot_ref=raw.get("retrieval_snapshot_ref"),
        policy_snapshot_ref=raw.get("policy_snapshot_ref"),
        reducer_version=raw.get("reducer_version"),
    )
    if raw.get("reducer_identity") != reward_memory_utility_reducer_identity(**context):
        raise ValueError("projection.reducer_identity is invalid")
    counts = {key: _non_negative_int(raw.get(key), f"projection.{key}") for key in _PROJECTION_COUNT_FIELDS}
    if counts["accepted_observation_count"] > MAX_PROJECTION_OBSERVATIONS:
        raise ValueError("projection.accepted_observation_count exceeds the input limit")
    if (
        counts["duplicate_observation_count"]
        > MAX_PROJECTION_OBSERVATIONS - counts["accepted_observation_count"]
    ):
        raise ValueError("projection.duplicate_observation_count exceeds delivery limit")
    for key in ("conflicting_observation_count", "rejected_observation_count"):
        if counts[key] > MAX_PROJECTION_OBSERVATIONS:
            raise ValueError(f"projection.{key} exceeds the input limit")
    if raw["last_observed_at"] is not None:
        _timestamp(raw["last_observed_at"], "projection.last_observed_at")
    if raw["last_observation_id"] is not None:
        _observation_ref(raw["last_observation_id"], "projection.last_observation_id")
    return status, context, counts


def _validate_projection_status(
    raw: Mapping[str, object],
    counts: Mapping[str, int],
    subjects: Sequence[Mapping[str, object]],
    status: str,
) -> None:
    if status == "rejected":
        if raw["ok"] is not False or raw["projection_ready"] is not False:
            raise ValueError("rejected projection has invalid readiness state")
        if any(counts[key] for key in _REJECTED_ZERO_COUNT_FIELDS):
            raise ValueError("rejected projection must not contain accepted state")
        if subjects or raw["last_observed_at"] is not None or raw["last_observation_id"] is not None:
            raise ValueError("rejected projection must not contain subjects or history")
    elif raw["ok"] is not True:
        raise ValueError("accepted projection must have ok=true")
    if status == "ready" and (
        counts["accepted_observation_count"] < 1
        or counts["conflicting_observation_count"]
        or counts["rejected_observation_count"]
        or raw["projection_ready"] is not True
    ):
        raise ValueError("ready projection has conflicting state")
    if status == "review_required":
        if raw["projection_ready"] is not False:
            raise ValueError("review-required projection must not be ready")
        if not counts["conflicting_observation_count"] and not any(
            _object(subject["review"], "subject.review")["state"] == "conflict" for subject in subjects
        ):
            raise ValueError("review-required projection has no review trigger")
    if status == "empty" and (
        counts["accepted_observation_count"]
        or counts["duplicate_observation_count"]
        or counts["conflicting_observation_count"]
        or counts["rejected_observation_count"]
        or subjects
        or raw["projection_ready"] is not False
    ):
        raise ValueError("empty projection has observation state")


def _validate_projection_history(
    raw: Mapping[str, object],
    counts: Mapping[str, int],
    context: _ReducerContext,
    status: str,
    subject_by_id: Mapping[str, Mapping[str, object]],
    validate_history_entry: Callable[[object, int], None] = _validate_history_entry,
) -> None:
    from .utility_reducer import (
        _latest,
        _observation_fingerprint,
        _observation_order_key,
        _reduce_subject,
        _subject_id,
    )

    history = raw.get("observation_history")
    if not isinstance(history, list) or len(history) > MAX_PROJECTION_HISTORY:
        raise ValueError("projection.observation_history must be bounded")
    if status == "rejected" and history:
        raise ValueError("rejected projection must not contain observation history")
    history_observations: list[dict[str, object]] = []
    history_subject_counts: dict[str, int] = {}
    history_by_subject: dict[str, list[dict[str, object]]] = {}
    history_ids: list[str] = []
    for index, entry_value in enumerate(history):
        validate_history_entry(entry_value, index)
        entry = _object(entry_value, f"projection.observation_history[{index}]")
        history_ids.append(str(entry["observation_id"]))
        try:
            normalized_entry = _observation_from_history(entry, context)
        except (ValueError, TypeError) as exc:
            raise ValueError(f"projection.observation_history[{index}] is not canonical") from exc
        if entry["observation_fingerprint"] != _observation_fingerprint(normalized_entry):
            raise ValueError(f"projection.observation_history[{index}].observation_fingerprint is invalid")
        expected_subject_id, _, _ = _subject_id(normalized_entry)
        if entry["subject_id"] != expected_subject_id:
            raise ValueError(f"projection.observation_history[{index}].subject_id is invalid")
        if expected_subject_id not in subject_by_id:
            raise ValueError(f"projection.observation_history[{index}] references an unknown subject")
        history_observations.append(normalized_entry)
        history_subject_counts[expected_subject_id] = history_subject_counts.get(expected_subject_id, 0) + 1
        history_by_subject.setdefault(expected_subject_id, []).append(normalized_entry)
    if len(history_ids) != len(set(history_ids)):
        raise ValueError("projection.observation_history contains duplicate ids")
    expected_truncated = counts["accepted_observation_count"] > MAX_PROJECTION_HISTORY
    if raw["observation_history_truncated"] != expected_truncated:
        raise ValueError("projection.observation_history_truncated is inconsistent")
    expected_length = MAX_PROJECTION_HISTORY if expected_truncated else counts["accepted_observation_count"]
    if len(history) != expected_length:
        raise ValueError("projection.observation_history length is inconsistent")
    if history_observations != sorted(history_observations, key=_observation_order_key):
        raise ValueError("projection.observation_history is not chronologically ordered")
    for subject_id, observed_count in history_subject_counts.items():
        subject_count = _non_negative_int(subject_by_id[subject_id]["observation_count"], "observation_count")
        if observed_count > subject_count:
            raise ValueError("projection history exceeds subject observation count")
    for subject_id, subject in subject_by_id.items():
        subject_history = history_by_subject.get(subject_id, [])
        if not subject_history:
            raise ValueError(f"projection subject {subject_id} is missing observation history")
        if subject["observation_count"] != len(subject_history) and not raw["observation_history_truncated"]:
            raise ValueError(f"projection subject {subject_id} observation count is inconsistent")
        for entry in subject_history:
            if entry["attribution_level"] != subject["attribution_level"]:
                raise ValueError(f"projection subject {subject_id} attribution level is inconsistent")
            if entry["memory_ref_digests"] != subject["memory_ref_digests"]:
                raise ValueError(f"projection subject {subject_id} memory digests are inconsistent")
        if not raw["observation_history_truncated"]:
            digests = tuple(_str_list(subject["memory_ref_digests"], "memory_ref_digests"))
            expected_subject = _reduce_subject(
                subject_id, str(subject["attribution_level"]), digests, subject_history
            )
            for key in _SUBJECT_PARITY_FIELDS:
                if subject[key] != expected_subject[key]:
                    raise ValueError(f"projection subject {subject_id} {key} is inconsistent")
        expected_subject_last_at, expected_subject_last_id = _latest(subject_history)
        if (
            subject["last_observed_at"] != expected_subject_last_at
            or subject["last_observation_id"] != expected_subject_last_id
        ):
            raise ValueError(f"projection subject {subject_id} latest observation fields are inconsistent")
    if history_observations:
        expected_last_at, expected_last_id = _latest(history_observations)
        if raw["last_observed_at"] != expected_last_at or raw["last_observation_id"] != expected_last_id:
            raise ValueError("projection latest observation fields are inconsistent")
    elif raw["last_observed_at"] is not None or raw["last_observation_id"] is not None:
        raise ValueError("projection latest observation fields require history")


def _validate_projection_rejections(
    raw: Mapping[str, object], counts: Mapping[str, int], status: str
) -> None:
    rejections = raw.get("rejections")
    if not isinstance(rejections, list) or len(rejections) > MAX_PROJECTION_REJECTIONS:
        raise ValueError("projection.rejections must be bounded")
    conflict_count = counts["conflicting_observation_count"]
    rejection_ids: list[str] = []
    rejection_delivery_counts: list[int] = []
    known_duplicate_lower_bound = 0
    for index, rejection in enumerate(rejections):
        item = _object(rejection, f"projection.rejections[{index}]")
        if set(item) - _CONFLICT_REJECTION_FIELDS or "reason_codes" not in item:
            raise ValueError("projection rejection shape is invalid")
        if status == "rejected":
            if set(item) != {"reason_codes"}:
                raise ValueError("rejected projection has delivery details")
        elif conflict_count and set(item) != _CONFLICT_REJECTION_FIELDS:
            raise ValueError("conflicting projection rejection shape is invalid")
        if "observation_id" in item:
            rejection_ids.append(_observation_ref(item["observation_id"], "projection rejection observation_id"))
        reason_codes = _opaque_refs(
            item["reason_codes"], f"projection.rejections[{index}].reason_codes",
            maximum=MAX_REVIEW_REASON_CODES, minimum=1,
        )
        if conflict_count and "conflicting_observation_delivery" not in reason_codes:
            raise ValueError("conflicting rejection reason is missing")
        delivery_count: int | None = None
        if "delivery_count" in item:
            value = item["delivery_count"]
            if isinstance(value, bool) or not isinstance(value, int) or value < 2:
                raise ValueError("projection rejection delivery_count is invalid")
            delivery_count = value
            rejection_delivery_counts.append(value)
        truncated = item.get("delivery_fingerprints_truncated")
        if "delivery_fingerprints_truncated" in item and not isinstance(truncated, bool):
            raise ValueError("projection rejection truncation flag is invalid")
        if "delivery_fingerprints" in item:
            fingerprints = _opaque_refs(
                item["delivery_fingerprints"], f"projection.rejections[{index}].delivery_fingerprints",
                maximum=MAX_CONFLICT_FINGERPRINTS, minimum=2,
            )
            if any(not _CONFLICT_FINGERPRINT_RE.fullmatch(v) for v in fingerprints):
                raise ValueError("projection rejection fingerprint is invalid")
            if delivery_count is not None and delivery_count < len(fingerprints):
                raise ValueError("projection rejection delivery_count is too small")
            if truncated is False and delivery_count is not None:
                known_duplicate_lower_bound += delivery_count - len(fingerprints)
            if truncated is True and (
                len(fingerprints) != MAX_CONFLICT_FINGERPRINTS
                or (delivery_count is not None and delivery_count <= len(fingerprints))
            ):
                raise ValueError("projection rejection truncation flag is inconsistent")
        elif conflict_count:
            raise ValueError("conflicting rejection fingerprints are missing")
        if conflict_count:
            if item["quarantine_proposed"] is not True:
                raise ValueError("conflicting rejection must propose quarantine")
            if item["automatic_deletion"] is not False or item["action_authority_granted"] is not False:
                raise ValueError("conflicting rejection boundary is invalid")
    if len(rejection_ids) != len(set(rejection_ids)):
        raise ValueError("projection rejections contain duplicate observation ids")
    if counts["duplicate_observation_count"] < known_duplicate_lower_bound:
        raise ValueError("projection duplicate count is below known delivery duplicates")
    if conflict_count == 0:
        if status == "rejected":
            if not rejections or counts["rejected_observation_count"] < 1:
                raise ValueError("rejected projection must include a rejection reason")
        elif rejections or counts["rejected_observation_count"]:
            raise ValueError("projection has rejected deliveries without conflicts")
    else:
        if len(rejections) != min(conflict_count, MAX_PROJECTION_REJECTIONS):
            raise ValueError("projection rejection count does not match conflicts")
        if counts["rejected_observation_count"] < conflict_count * 2:
            raise ValueError("projection rejected count is inconsistent with conflicts")
        if (
            len(rejections) == conflict_count
            and len(rejection_delivery_counts) == len(rejections)
            and counts["rejected_observation_count"] != sum(rejection_delivery_counts)
        ):
            raise ValueError("projection rejected count does not match delivery facts")


def _validate_projection_review_proposals(
    raw: Mapping[str, object],
    status: str,
    subjects: Sequence[Mapping[str, object]],
    subject_by_id: Mapping[str, Mapping[str, object]],
) -> None:
    proposals = raw.get("review_proposals")
    if not isinstance(proposals, list) or len(proposals) > MAX_PROJECTION_SUBJECTS:
        raise ValueError("projection.review_proposals must be bounded")
    expected_proposal_subjects = {
        str(subject["subject_id"]): subject
        for subject in subjects
        if _object(subject["review"], "subject.review")["state"] != "none"
    }
    seen_proposal_subjects: set[str] = set()
    for index, proposal_value in enumerate(proposals):
        label = f"projection.review_proposals[{index}]"
        proposal = _object(proposal_value, label)
        _exact_fields(proposal, _REVIEW_PROPOSAL_FIELDS, label)
        proposal_subject_id = _ref(proposal["subject_id"], "review proposal subject_id")
        if proposal_subject_id in seen_proposal_subjects:
            raise ValueError("projection review proposals contain duplicate subjects")
        seen_proposal_subjects.add(proposal_subject_id)
        proposal_subject = subject_by_id.get(proposal_subject_id)
        if proposal_subject is None:
            raise ValueError("review proposal references an unknown subject")
        subject_review = _object(proposal_subject["review"], "subject.review")
        if subject_review["state"] == "none":
            raise ValueError("review proposal references a subject without review")
        _enum(proposal["attribution_level"], ATTRIBUTION_LEVELS, "review proposal attribution_level")
        _memory_digests(proposal["memory_ref_digests"], "review proposal memory_ref_digests")
        _enum(proposal["state"], _REVIEW_STATES, "review proposal state")
        _enum(proposal["proposed_action"], _REVIEW_ACTIONS, "review proposal action")
        _opaque_refs(proposal["reason_codes"], f"{label}.reason_codes", maximum=MAX_REVIEW_REASON_CODES)
        if not isinstance(proposal["quarantine_proposed"], bool):
            raise ValueError("review proposal quarantine flag is invalid")
        if proposal["quarantine_proposed"] != (proposal["state"] == "conflict"):
            raise ValueError("review proposal quarantine flag is inconsistent")
        if proposal["automatic_deletion"] is not False or proposal["action_authority_granted"] is not False:
            raise ValueError("review proposal boundary is invalid")
        if proposal["attribution_level"] != proposal_subject["attribution_level"]:
            raise ValueError("review proposal attribution level is inconsistent")
        if proposal["memory_ref_digests"] != proposal_subject["memory_ref_digests"]:
            raise ValueError("review proposal memory digests are inconsistent")
        for key in ("state", "proposed_action", "reason_codes", "quarantine_proposed"):
            if proposal[key] != subject_review[key]:
                raise ValueError(f"review proposal {key} is inconsistent")
    if seen_proposal_subjects != set(expected_proposal_subjects):
        raise ValueError("review proposals do not match subject review state")
    if status == "rejected" and proposals:
        raise ValueError("rejected projection must not contain review proposals")


def validate_reward_memory_utility_projection(projection: Mapping[str, object]) -> dict[str, object]:
    """Validate and return a normalized public utility projection."""

    from .utility_reducer import _attribution_counts

    raw = _object(projection, "projection")
    status, context, counts = _validate_projection_header(raw)
    raw_subjects = raw.get("subjects")
    if not isinstance(raw_subjects, list) or len(raw_subjects) > MAX_PROJECTION_SUBJECTS:
        raise ValueError("projection.subjects must be a bounded list")
    seen_subject_ids: set[str] = set()
    subjects: list[Mapping[str, object]] = []
    subject_by_id: dict[str, Mapping[str, object]] = {}
    for index, subject_value in enumerate(raw_subjects):
        subject = _object(subject_value, f"projection.subjects[{index}]")
        _validate_subject(subject, index, seen_subject_ids)
        _validate_aggregate_subject_semantics(subject, f"projection.subjects[{index}]")
        subjects.append(subject)
        subject_by_id[str(subject["subject_id"])] = subject

    item_count, set_count, unresolved_count = _attribution_counts(subjects)
    for key, actual in (
        ("subject_count", len(subjects)),
        ("item_subject_count", item_count),
        ("set_subject_count", set_count),
        ("unresolved_lineage_count", unresolved_count),
    ):
        if counts[key] != actual:
            raise ValueError(f"projection.{key} does not match subjects")
    if counts["accepted_observation_count"] != sum(
        _non_negative_int(item["observation_count"], "observation_count") for item in subjects
    ):
        raise ValueError("projection.accepted_observation_count does not match subjects")
    if counts["lineage_observation_count"] != counts["accepted_observation_count"]:
        raise ValueError("projection.lineage_observation_count does not match accepted observations")

    _validate_projection_status(raw, counts, subjects, status)
    _validate_projection_history(
        raw, counts, context, status, subject_by_id, _validate_history_entry
    )
    _validate_projection_rejections(raw, counts, status)
    _validate_projection_review_proposals(raw, status, subjects, subject_by_id)
    return dict(raw)


__all__ = [
    "MAX_CONFLICT_FINGERPRINTS",
    "MAX_HISTORY_EVIDENCE_REFS",
    "MAX_PROJECTION_HISTORY",
    "MAX_PROJECTION_OBSERVATIONS",
    "MAX_PROJECTION_REJECTIONS",
    "MAX_PROJECTION_SUBJECTS",
    "MAX_REVIEW_REASON_CODES",
    "MEMORY_UTILITY_PROJECTION_SCHEMA_VERSION",
    "MEMORY_UTILITY_REDUCER_VERSION",
    "UTILITY_MAX",
    "UTILITY_MIN",
    "_validate_aggregate_subject_semantics",
    "_validate_history_entry",
    "_validate_projection_header",
    "_validate_projection_history",
    "_validate_projection_rejections",
    "_validate_projection_review_proposals",
    "_validate_projection_status",
    "_validate_subject",
    "validate_reward_memory_utility_projection",
]
