"""Deterministic, read-only reduction of post-outcome memory utility.

Stage 1 owns the observation contract.  This module only reduces already
validated observations into a bounded projection; it never calls a provider or
changes memory, ranking, authority, or the main work lane.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from datetime import datetime

from .memory_utility import (
    ATTRIBUTION_LEVELS as ATTRIBUTION_LEVELS,
    RewardMemoryUtilityObservationValidationError,
    _SCOPE_FIELDS as _SCOPE_FIELDS,
    validate_reward_memory_utility_observation,
)
from .utility_projection_validation import (
    MAX_CONFLICT_FINGERPRINTS as MAX_CONFLICT_FINGERPRINTS,
    MAX_HISTORY_EVIDENCE_REFS as MAX_HISTORY_EVIDENCE_REFS,
    MAX_PROJECTION_HISTORY as MAX_PROJECTION_HISTORY,
    MAX_PROJECTION_OBSERVATIONS as MAX_PROJECTION_OBSERVATIONS,
    MAX_PROJECTION_REJECTIONS as MAX_PROJECTION_REJECTIONS,
    MAX_PROJECTION_SUBJECTS as MAX_PROJECTION_SUBJECTS,
    MAX_REVIEW_REASON_CODES as MAX_REVIEW_REASON_CODES,
    MEMORY_UTILITY_PROJECTION_SCHEMA_VERSION as MEMORY_UTILITY_PROJECTION_SCHEMA_VERSION,
    MEMORY_UTILITY_REDUCER_VERSION as MEMORY_UTILITY_REDUCER_VERSION,
    UTILITY_MAX as UTILITY_MAX,
    UTILITY_MIN as UTILITY_MIN,
    _CONFLICT_FINGERPRINT_RE as _CONFLICT_FINGERPRINT_RE,
    _CONFLICT_REJECTION_FIELDS as _CONFLICT_REJECTION_FIELDS,
    _EVIDENCE_ORDER as _EVIDENCE_ORDER,
    _EVIDENCE_RANK as _EVIDENCE_RANK,
    _LABEL_DIRECTIONS as _LABEL_DIRECTIONS,
    _MEMORY_DIGEST_RE as _MEMORY_DIGEST_RE,
    _OBSERVATION_ID_RE as _OBSERVATION_ID_RE,
    _PROJECTION_BOOL_FIELDS as _PROJECTION_BOOL_FIELDS,
    _PROJECTION_COUNT_FIELDS as _PROJECTION_COUNT_FIELDS,
    _PROJECTION_FALSE_FIELDS as _PROJECTION_FALSE_FIELDS,
    _PROJECTION_FIELDS as _PROJECTION_FIELDS,
    _PROJECTION_STATUSES as _PROJECTION_STATUSES,
    _REF_RE as _REF_RE,
    _REJECTED_ZERO_COUNT_FIELDS as _REJECTED_ZERO_COUNT_FIELDS,
    _REVIEW_ACTIONS as _REVIEW_ACTIONS,
    _REVIEW_PROPOSAL_FIELDS as _REVIEW_PROPOSAL_FIELDS,
    _REVIEW_STATES as _REVIEW_STATES,
    _SUBJECT_PARITY_FIELDS as _SUBJECT_PARITY_FIELDS,
    _UTILITY_LABEL_ORDER as _UTILITY_LABEL_ORDER,
    _ReducerContext as _ReducerContext,
    _assert_canonical_list as _assert_canonical_list,
    _bounded as _bounded,
    _enum as _enum,
    _exact_fields as _exact_fields,
    _finite_float as _finite_float,
    _memory_digests as _memory_digests,
    _non_negative_int as _non_negative_int,
    _object as _object,
    _observation_from_history as _observation_from_history,
    _observation_ref as _observation_ref,
    _opaque_refs as _opaque_refs,
    _ref as _ref,
    _scope as _scope,
    _str_list as _str_list,
    _timestamp as _timestamp,
    _validate_projection_header as _validate_projection_header,
    _validate_projection_history as _validate_projection_history,
    _validate_projection_rejections as _validate_projection_rejections,
    _validate_projection_review_proposals as _validate_projection_review_proposals,
    _validate_projection_status as _validate_projection_status,
    validate_reward_memory_utility_projection as validate_reward_memory_utility_projection,
)


def _observation_order_key(observation: Mapping[str, object]) -> tuple[datetime, str, str]:
    created_at = str(observation["created_at"])
    return (
        datetime.fromisoformat(created_at.replace("Z", "+00:00")),
        # Preserve a deterministic tie-breaker for equivalent instants written
        # with different timezone offsets.  Without this, retry order could
        # change the representative timestamp in the projection.
        created_at,
        str(observation["observation_id"]),
    )


def _canonical(value: Mapping[str, object]) -> str:
    try:
        encoded = json.dumps(
            dict(value),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError("projection input must be canonical JSON data") from exc
    return encoded.decode("utf-8")


def _digest(value: Mapping[str, object], prefix: str) -> str:
    return f"{prefix}{hashlib.sha256(_canonical(value).encode('utf-8')).hexdigest()}"


def _observation_fingerprint(observation: Mapping[str, object]) -> str:
    """Fingerprint one semantic delivery, ignoring retry-only creation time."""

    return _digest({k: v for k, v in observation.items() if k != "created_at"}, "muof_")


def _normalized_context(
    *,
    scope: object,
    retrieval_snapshot_ref: object,
    policy_snapshot_ref: object,
    reducer_version: object,
) -> _ReducerContext:
    return {
        "scope": _scope(scope),
        "retrieval_snapshot_ref": _ref(retrieval_snapshot_ref, "retrieval_snapshot_ref"),
        "policy_snapshot_ref": _ref(policy_snapshot_ref, "policy_snapshot_ref"),
        "reducer_version": _ref(reducer_version, "reducer_version"),
    }


def reward_memory_utility_reducer_identity(
    *,
    scope: Mapping[str, object],
    retrieval_snapshot_ref: str,
    policy_snapshot_ref: str,
    reducer_version: str = MEMORY_UTILITY_REDUCER_VERSION,
) -> str:
    """Return the stable identity of one reducer scope and version."""

    context = _normalized_context(
        scope=scope,
        retrieval_snapshot_ref=retrieval_snapshot_ref,
        policy_snapshot_ref=policy_snapshot_ref,
        reducer_version=reducer_version,
    )
    return _digest({"schema_version": MEMORY_UTILITY_PROJECTION_SCHEMA_VERSION, **context}, "mur_")


def _subject_id(observation: Mapping[str, object]) -> tuple[str, str, tuple[str, ...]]:
    level = str(observation["attribution_level"])
    digests = tuple(_str_list(observation["memory_ref_digests"], "memory_ref_digests"))
    identity: dict[str, object] = {"attribution_level": level, "memory_ref_digests": list(digests)}
    if level == "none":
        identity["application_receipt_id"] = observation["application_receipt_id"]
        return _digest(identity, "mul_"), level, digests
    return _digest(identity, "mui_" if level == "item" else "mus_"), level, digests


class _ObservationContextMismatch(ValueError):
    def __init__(self, reason_codes: Sequence[str]) -> None:
        self.reason_codes = tuple(sorted(set(reason_codes)))
        super().__init__(",".join(self.reason_codes))


def _attribution_counts(subjects: Sequence[Mapping[str, object]]) -> tuple[int, int, int]:
    return (
        sum(item.get("attribution_level") == "item" for item in subjects),
        sum(item.get("attribution_level") == "set" for item in subjects),
        sum(item.get("attribution_level") == "none" for item in subjects),
    )


def _base_projection(
    context: _ReducerContext,
    *,
    ok: bool,
    status: str,
    projection_ready: bool,
    reducer_identity: str,
    accepted_observation_count: int = 0,
    duplicate_observation_count: int = 0,
    conflicting_observation_count: int = 0,
    rejected_observation_count: int = 0,
    lineage_observation_count: int = 0,
    subjects: list[dict[str, object]] | None = None,
    history: list[dict[str, object]] | None = None,
    history_truncated: bool = False,
    rejections: list[dict[str, object]] | None = None,
    review_proposals: list[dict[str, object]] | None = None,
    last_observed_at: str | None = None,
    last_observation_id: str | None = None,
) -> dict[str, object]:
    subject_rows = subjects or []
    item_count, set_count, unresolved_count = _attribution_counts(subject_rows)
    return {
        "ok": ok,
        "schema_version": MEMORY_UTILITY_PROJECTION_SCHEMA_VERSION,
        "status": status,
        "projection_ready": projection_ready,
        "reducer_version": context["reducer_version"],
        "reducer_identity": reducer_identity,
        "scope": dict(context["scope"]),
        "retrieval_snapshot_ref": context["retrieval_snapshot_ref"],
        "policy_snapshot_ref": context["policy_snapshot_ref"],
        "accepted_observation_count": accepted_observation_count,
        "duplicate_observation_count": duplicate_observation_count,
        "conflicting_observation_count": conflicting_observation_count,
        "rejected_observation_count": rejected_observation_count,
        "lineage_observation_count": lineage_observation_count,
        "subject_count": len(subject_rows),
        "item_subject_count": item_count,
        "set_subject_count": set_count,
        "unresolved_lineage_count": unresolved_count,
        "last_observed_at": last_observed_at,
        "last_observation_id": last_observation_id,
        "subjects": subject_rows,
        "observation_history": history or [],
        "observation_history_truncated": history_truncated,
        "rejections": rejections or [],
        "review_proposals": review_proposals or [],
        "read_only": True,
        "grants_new_action_authority": False,
        "provider_write_performed": False,
        "external_writes_performed": False,
        "raw_content_captured": False,
    }


def _rejected_projection(
    context: _ReducerContext | None, *, reason_codes: list[str], rejected_count: int = 1
) -> dict[str, object]:
    safe_context: _ReducerContext = context or {
        "scope": {key: "rejected" for key in sorted(_SCOPE_FIELDS)},
        "retrieval_snapshot_ref": "rejected",
        "policy_snapshot_ref": "rejected",
        "reducer_version": MEMORY_UTILITY_REDUCER_VERSION,
    }
    projection = _base_projection(
        safe_context,
        ok=False,
        status="rejected",
        projection_ready=False,
        reducer_identity=reward_memory_utility_reducer_identity(**safe_context),
        rejected_observation_count=rejected_count,
        rejections=[{"reason_codes": sorted(set(reason_codes))}],
    )
    # Rejected packets are still public projection packets.  Validate them at
    # the boundary so callers never receive a shape that the readback validator
    # would reject.
    return validate_reward_memory_utility_projection(projection)


def _validate_observation_batch(
    observations: Sequence[Mapping[str, object]], *, context: _ReducerContext
) -> tuple[list[dict[str, object]], list[dict[str, object]], int, int]:
    if isinstance(observations, (str, bytes, bytearray)) or not isinstance(observations, Sequence):
        raise ValueError("observations must be a list")
    if len(observations) > MAX_PROJECTION_OBSERVATIONS:
        raise ValueError("observations exceed the bounded reducer input limit")
    normalized: list[dict[str, object]] = []
    for index, raw in enumerate(observations):
        if not isinstance(raw, Mapping):
            raise ValueError(f"observation[{index}] must be an object")
        try:
            validated = validate_reward_memory_utility_observation(dict(raw))
        except RewardMemoryUtilityObservationValidationError as exc:
            raise RewardMemoryUtilityObservationValidationError(
                exc.reason_code, f"observation[{index}] {exc}"
            ) from exc
        item: dict[str, object] = {str(key): value for key, value in validated.items()}
        mismatches = [
            reason
            for field, expected, reason in (
                ("scope", context["scope"], "scope_mismatch"),
                (
                    "retrieval_snapshot_ref",
                    context["retrieval_snapshot_ref"],
                    "retrieval_snapshot_mismatch",
                ),
                (
                    "policy_snapshot_ref",
                    context["policy_snapshot_ref"],
                    "policy_snapshot_mismatch",
                ),
            )
            if item[field] != expected
        ]
        if mismatches:
            raise _ObservationContextMismatch(mismatches)
        normalized.append(item)

    deliveries: dict[str, dict[str, dict[str, object]]] = {}
    fingerprint_counts: dict[str, dict[str, int]] = {}
    delivery_counts: dict[str, int] = {}
    for item in normalized:
        fingerprint = _observation_fingerprint(item)
        observation_id = str(item["observation_id"])
        versions = deliveries.setdefault(observation_id, {})
        counts = fingerprint_counts.setdefault(observation_id, {})
        prior = versions.get(fingerprint)
        if prior is None or _observation_order_key(item) < _observation_order_key(prior):
            versions[fingerprint] = item
        counts[fingerprint] = counts.get(fingerprint, 0) + 1
        delivery_counts[observation_id] = delivery_counts.get(observation_id, 0) + 1

    unique: list[dict[str, object]] = []
    conflicts: list[dict[str, object]] = []
    duplicate_count = conflicting_delivery_count = 0
    for observation_id in sorted(deliveries):
        versions = deliveries[observation_id]
        duplicate_count += sum(max(0, c - 1) for c in fingerprint_counts[observation_id].values())
        if len(versions) > 1:
            conflicting_delivery_count += delivery_counts[observation_id]
            conflicts.append({
                "observation_id": observation_id,
                "reason_codes": ["conflicting_observation_delivery"],
                "delivery_count": delivery_counts[observation_id],
                "delivery_fingerprints": sorted(versions)[:MAX_CONFLICT_FINGERPRINTS],
                "delivery_fingerprints_truncated": len(versions) > MAX_CONFLICT_FINGERPRINTS,
                "quarantine_proposed": True,
                "automatic_deletion": False,
                "action_authority_granted": False,
            })
            continue
        unique.append(next(iter(versions.values())))
    unique.sort(key=lambda item: str(item["observation_id"]))
    return unique, conflicts, duplicate_count, conflicting_delivery_count


def _latest(observations: Sequence[Mapping[str, object]]) -> tuple[str | None, str | None]:
    if not observations:
        return None, None
    latest = max(observations, key=_observation_order_key)
    return str(latest["created_at"]), str(latest["observation_id"])


def _combined_confidence(observations: Sequence[Mapping[str, object]]) -> float:
    remaining = 1.0
    for observation in observations:
        confidence = _finite_float(observation["confidence"], "observation.confidence")
        remaining *= 1.0 - min(1.0, max(0.0, confidence))
    return _bounded(1.0 - remaining, 0.0, 1.0)


def _evidence_label_summary(observations: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    """Return sparse sufficient facts for validating truncated projections."""

    result: list[dict[str, object]] = []
    for basis in _EVIDENCE_ORDER:
        for utility_label in _UTILITY_LABEL_ORDER:
            matching = [
                obs for obs in observations
                if obs["evidence_basis"] == basis and obs["utility_label"] == utility_label
            ]
            if matching:
                result.append({
                    "evidence_basis": basis,
                    "utility_label": utility_label,
                    "observation_count": len(matching),
                    "combined_confidence": _combined_confidence(matching),
                })
    return result


def _review(*, state: str, action: str, reason_codes: Sequence[str]) -> dict[str, object]:
    return {
        "state": state,
        "proposed_action": action,
        "reason_codes": sorted(set(reason_codes)),
        "quarantine_proposed": state == "conflict",
        "automatic_deletion": False,
        "action_authority_granted": False,
    }


def _reduce_subject(
    subject_id: str,
    attribution_level: str,
    memory_ref_digests: tuple[str, ...],
    observations: Sequence[Mapping[str, object]],
) -> dict[str, object]:
    support = {label: 0 for label in _UTILITY_LABEL_ORDER}
    evidence_strength = {basis: 0 for basis in _EVIDENCE_ORDER}
    for observation in observations:
        support[str(observation["utility_label"])] += 1
        evidence_strength[str(observation["evidence_basis"])] += 1

    strongest_basis = max(
        (basis for basis, count in evidence_strength.items() if count),
        key=lambda basis: (_EVIDENCE_RANK[basis], basis),
    )
    known = [item for item in observations if str(item["utility_label"]) in _LABEL_DIRECTIONS]
    effective_label, effective_basis = "unknown", strongest_basis
    confidence = utility = 0.0
    uncertainty = 1.0
    review_state = review_action = "none"
    review_reasons: list[str] = []

    if attribution_level == "none":
        review_state, review_action = "unresolved_attribution", "collect_attribution"
        review_reasons.append("attribution_not_established")
    elif known:
        strongest_rank = max(_EVIDENCE_RANK[str(item["evidence_basis"])] for item in observations)
        strongest = [
            item for item in observations if _EVIDENCE_RANK[str(item["evidence_basis"])] == strongest_rank
        ]
        effective_basis = str(strongest[0]["evidence_basis"])
        strongest_labels = {str(item["utility_label"]) for item in strongest}
        directional = [item for item in strongest if str(item["utility_label"]) in _LABEL_DIRECTIONS]
        directional_labels = {str(item["utility_label"]) for item in directional}
        has_lower_direction = any(
            str(item["utility_label"]) in _LABEL_DIRECTIONS
            and _EVIDENCE_RANK[str(item["evidence_basis"])] < strongest_rank
            for item in observations
        )
        if "unknown" in strongest_labels:
            # An explicit unknown at the strongest tier is a conservative
            # decision: weaker directional inference cannot manufacture a
            # utility direction that the stronger evidence did not establish.
            if directional or has_lower_direction:
                review_state, review_action = "conflict", "manual_review"
                review_reasons.append("strongest_evidence_unknown")
            if len(directional_labels) > 1:
                review_state, review_action = "conflict", "manual_review"
                review_reasons.append("same_evidence_tier_conflict")
        elif len(directional_labels) != 1:
            effective_basis = max(
                (str(item["evidence_basis"]) for item in strongest),
                key=lambda basis: (_EVIDENCE_RANK[basis], basis),
            )
            review_state, review_action = "conflict", "manual_review"
            review_reasons.append("same_evidence_tier_conflict")
        else:
            effective_label = next(iter(directional_labels))
            effective_basis = str(directional[0]["evidence_basis"])
            confidence = _combined_confidence(directional)
            utility = _bounded(_LABEL_DIRECTIONS[effective_label] * confidence, UTILITY_MIN, UTILITY_MAX)
            uncertainty = _bounded(1.0 - confidence, 0.0, 1.0)
            if effective_label == "harmful":
                review_state, review_action = "attenuation_proposed", "attenuate_or_review"
                review_reasons.append("negative_utility_requires_review")

    last_observed_at, last_observation_id = _latest(observations)
    return {
        "subject_id": subject_id,
        "attribution_level": attribution_level,
        "memory_ref_digests": list(memory_ref_digests),
        "utility_estimate": utility,
        "utility_bounds": {"min": UTILITY_MIN, "max": UTILITY_MAX},
        "effective_utility_label": effective_label,
        "effective_evidence_basis": effective_basis,
        "confidence": confidence,
        "uncertainty": uncertainty,
        "support": support,
        "evidence_strength": evidence_strength,
        "evidence_label_summary": _evidence_label_summary(observations),
        "observation_count": len(observations),
        "last_observed_at": last_observed_at,
        "last_observation_id": last_observation_id,
        "review": _review(state=review_state, action=review_action, reason_codes=review_reasons),
        "read_only": True,
        "automatic_deletion": False,
        "action_authority_granted": False,
    }


def _history_entry(observation: Mapping[str, object], subject_id: str) -> dict[str, object]:
    return {
        "observation_id": observation["observation_id"],
        "observation_fingerprint": _observation_fingerprint(observation),
        "subject_id": subject_id,
        "application_receipt_id": observation["application_receipt_id"],
        "outcome_ref": observation["outcome_ref"],
        "memory_ref_digests": _str_list(observation["memory_ref_digests"], "memory_ref_digests"),
        "attribution_level": observation["attribution_level"],
        "utility_label": observation["utility_label"],
        "evidence_basis": observation["evidence_basis"],
        "confidence": observation["confidence"],
        "reason_codes": _str_list(observation["reason_codes"], "reason_codes"),
        "evidence_refs": _str_list(observation["evidence_refs"], "evidence_refs"),
        "evaluator_ref": observation["evaluator_ref"],
        "evaluation_version": observation["evaluation_version"],
        "created_at": observation["created_at"],
    }


def _bound_history(history: Sequence[dict[str, object]]) -> tuple[list[dict[str, object]], bool]:
    """Retain every subject's latest entry before filling the history budget."""

    ordered = sorted(history, key=_observation_order_key)
    if len(ordered) <= MAX_PROJECTION_HISTORY:
        return ordered, False

    latest_by_subject: dict[str, dict[str, object]] = {}
    for entry in ordered:
        latest_by_subject[str(entry["subject_id"])] = entry

    retained = list(latest_by_subject.values())
    retained_ids = {str(entry["observation_id"]) for entry in retained}
    for entry in reversed(ordered):
        if len(retained) >= MAX_PROJECTION_HISTORY:
            break
        observation_id = str(entry["observation_id"])
        if observation_id not in retained_ids:
            retained.append(entry)
            retained_ids.add(observation_id)
    return sorted(retained, key=_observation_order_key), True


def reduce_reward_memory_utility_observations(
    observations: Sequence[Mapping[str, object]],
    *,
    scope: Mapping[str, object],
    retrieval_snapshot_ref: str,
    policy_snapshot_ref: str,
    reducer_version: str = MEMORY_UTILITY_REDUCER_VERSION,
    previous_projection: Mapping[str, object] | None = None,
    strict: bool = False,
) -> dict[str, object]:
    """Reduce a complete append-only observation stream into a read-only packet.

    Callers should pass the complete observation stream on every invocation.
    Exact duplicate deliveries are collapsed, while a changed payload under the
    same ``observation_id`` is quarantined as a conflicting delivery.  The
    optional previous projection is an identity guard; it is not a second
    source of observations and is never mutated.
    """

    context: _ReducerContext | None = None
    try:
        context = _normalized_context(
            scope=scope,
            retrieval_snapshot_ref=retrieval_snapshot_ref,
            policy_snapshot_ref=policy_snapshot_ref,
            reducer_version=reducer_version,
        )
        identity = reward_memory_utility_reducer_identity(**context)
        if previous_projection is not None:
            prior = validate_reward_memory_utility_projection(previous_projection)
            if (
                prior["scope"] != context["scope"]
                or prior["retrieval_snapshot_ref"] != context["retrieval_snapshot_ref"]
                or prior["policy_snapshot_ref"] != context["policy_snapshot_ref"]
                or prior["reducer_version"] != context["reducer_version"]
                or prior["reducer_identity"] != identity
            ):
                return _rejected_projection(context, reason_codes=["reducer_identity_mismatch"])
        normalized, conflicts, duplicate_count, conflicting_delivery_count = (
            _validate_observation_batch(observations, context=context)
        )
    except RewardMemoryUtilityObservationValidationError as exc:
        if strict:
            raise
        return _rejected_projection(context, reason_codes=[exc.reason_code], rejected_count=1)
    except _ObservationContextMismatch as exc:
        if strict:
            raise
        return _rejected_projection(context, reason_codes=list(exc.reason_codes), rejected_count=1)
    except (OverflowError, ValueError, TypeError):
        if strict:
            raise
        return _rejected_projection(context, reason_codes=["observation_malformed"], rejected_count=1)

    grouped: dict[tuple[str, tuple[str, ...]], list[dict[str, object]]] = {}
    subject_ids: dict[tuple[str, tuple[str, ...]], str] = {}
    for observation in normalized:
        subject_id, level, digests = _subject_id(observation)
        group_key = (level, digests if level != "none" else (subject_id,))
        grouped.setdefault(group_key, []).append(observation)
        subject_ids[group_key] = subject_id

    if len(grouped) > MAX_PROJECTION_SUBJECTS:
        return _rejected_projection(
            context, reason_codes=["projection_subject_limit_exceeded"], rejected_count=len(normalized)
        )

    subjects: list[dict[str, object]] = []
    history: list[dict[str, object]] = []
    review_proposals: list[dict[str, object]] = []
    for group_key in sorted(grouped):
        level, key_digests = group_key
        subject_observations = sorted(grouped[group_key], key=lambda item: str(item["observation_id"]))
        subject_id = subject_ids[group_key]
        digests = (
            tuple(_str_list(subject_observations[0]["memory_ref_digests"], "memory_ref_digests"))
            if level == "none"
            else key_digests
        )
        subject = _reduce_subject(subject_id, level, digests, subject_observations)
        subjects.append(subject)
        history.extend(_history_entry(item, subject_id) for item in subject_observations)
        review = _object(subject["review"], "subject.review")
        if review["state"] != "none":
            review_proposals.append({
                "subject_id": subject_id,
                "attribution_level": level,
                "memory_ref_digests": list(digests),
                **review,
                "reason_codes": _str_list(review["reason_codes"], "review.reason_codes"),
            })

    bounded_history, history_truncated = _bound_history(history)
    rejections = sorted(conflicts, key=lambda item: str(item.get("observation_id") or ""))[
        :MAX_PROJECTION_REJECTIONS
    ]
    accepted_count, conflict_count = len(normalized), len(conflicts)
    subject_conflict = any(proposal["state"] == "conflict" for proposal in review_proposals)
    latest_at, latest_id = _latest(normalized)
    status = (
        "review_required"
        if (conflict_count or subject_conflict)
        else ("ready" if accepted_count else "empty")
    )
    projection = _base_projection(
        context,
        ok=True,
        status=status,
        projection_ready=bool(accepted_count and not conflict_count and not subject_conflict),
        reducer_identity=identity,
        accepted_observation_count=accepted_count,
        duplicate_observation_count=duplicate_count,
        conflicting_observation_count=conflict_count,
        rejected_observation_count=conflicting_delivery_count,
        lineage_observation_count=accepted_count,
        subjects=subjects,
        history=bounded_history,
        history_truncated=history_truncated,
        rejections=rejections,
        review_proposals=review_proposals,
        last_observed_at=latest_at,
        last_observation_id=latest_id,
    )
    return validate_reward_memory_utility_projection(projection)


# Compatibility-friendly names for callers that prefer a builder or a shorter reducer name.
build_reward_memory_utility_projection = reduce_reward_memory_utility_observations
reduce_reward_memory_utility = reduce_reward_memory_utility_observations


__all__ = [
    "MEMORY_UTILITY_PROJECTION_SCHEMA_VERSION",
    "MEMORY_UTILITY_REDUCER_VERSION",
    "UTILITY_MIN",
    "UTILITY_MAX",
    "build_reward_memory_utility_projection",
    "reduce_reward_memory_utility",
    "reduce_reward_memory_utility_observations",
    "reward_memory_utility_reducer_identity",
    "validate_reward_memory_utility_projection",
]
