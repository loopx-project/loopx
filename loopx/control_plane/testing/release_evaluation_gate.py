"""Deterministic validation for LoopX's four-state a+b release evaluation ledger."""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from ...public_safe_text import find_private_text_match, find_public_safe_local_path
from ..content_digest import BARE_SHA256_PATTERN
from ..runtime.public_safety import validate_public_safe_value
from .release_metadata import checkout_release_metadata


HORIZON_SCHEMA_VERSION = "loopx_commander_horizon_v0"
RUBRIC_SNAPSHOT_SCHEMA_VERSION = "loopx_commander_rubric_snapshot_v0"
RELEASE_EVALUATION_SCHEMA_VERSION = "loopx_release_evaluation_v0"
RELEASE_EVALUATION_GATE_RECEIPT_SCHEMA_VERSION = (
    "release_evaluation_gate_receipt_v0"
)
HELD_OUT_VERIFY_TREE_ATTESTATION_SCHEMA_VERSION = (
    "held_out_verify_tree_attestation_v0"
)

_SEMVER_RE = re.compile(
    r"^(?P<major>0|[1-9][0-9]*)\.(?P<minor>0|[1-9][0-9]*)\.(?P<patch>0|[1-9][0-9]*)"
    r"(?:[-+][0-9A-Za-z.-]+)?$"
)
_HEX_SHA_RE = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?$")
_SAFE_ATTESTATION_TOKEN_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9_.:@+/\-]{0,159}$"
)
_PRIVATE_SUITE_REF_RE = re.compile(
    r"(?:^|[\s/\\'\"`(\[:=])suites[/\\]", re.IGNORECASE
)
_HELD_OUT_VERIFY_TREE_ATTESTATION_FIELDS = frozenset(
    {
        "schema_version",
        "pack_id",
        "tier",
        "candidate_core_sha",
        "pinned_tree_sha",
        "manifest_sha256",
        "passed_count",
        "failed_count",
        "skipped_count",
        "exit_code",
        "generated_at",
        "attestation_sha256",
    }
)
_DEFAULT_HELD_OUT_VERIFY_TREE_B_CAP = 16.0
_EXPECTED_DOMAIN_IDS = ("D1", "D2", "D3", "D4", "D5", "D6", "D7", "D8")
_EVALUATION_MODES = ("retrospective_git_audit", "release_gate_qualified")
_GENERATION_STATUSES = ("eol", "superseded", "active_stable", "candidate", "horizon")
_BREAKDOWN_SCOPES = ("domain_aggregate", "full_41_battlelines")
_DIMENSION_KEYS = ("A", "B", "C", "D")


@dataclass(frozen=True)
class _RubricSpec:
    rubric_version: str
    effective_from_series: str | None
    weights: dict[str, float]
    battleline_meta: dict[str, tuple[str, int]]
    domain_battlelines: dict[str, list[str]]
    c_cap: float
    d_cap: float
    b_dual_stack_ci_cap: float | None
    c_regression_cap: float | None
    b_held_out_verify_tree_cap: float | None = None
    require_held_out_verify_tree_attestation: bool = False
    superseded_by: str | None = None
    superseded_from_series: str | None = None
    retained_through_series: str | None = None


def parse_semver_tuple(version: str) -> tuple[int, int, int]:
    """Parse SemVer major/minor/patch integers from a package version string."""
    match = _SEMVER_RE.fullmatch(version.strip())
    if match is None:
        raise ValueError(f"invalid SemVer package version: {version!r}")
    return (
        int(match.group("major")),
        int(match.group("minor")),
        int(match.group("patch")),
    )


def classify_semver_transition(
    candidate_version: str,
    prior_stable_version: str | None,
) -> str:
    """Classify version change relative to prior stable as major, minor, patch, or same."""
    candidate = parse_semver_tuple(candidate_version)
    if prior_stable_version is None or not prior_stable_version.strip():
        return "major" if candidate[1] == 0 and candidate[2] == 0 else "minor"
    prior = parse_semver_tuple(prior_stable_version)
    if candidate < prior:
        raise ValueError(
            f"candidate version {candidate_version!r} regresses behind prior stable "
            f"{prior_stable_version!r}"
        )
    if candidate[0] > prior[0]:
        return "major"
    if candidate[1] > prior[1]:
        return "minor"
    if candidate[2] > prior[2]:
        return "patch"
    return "same"


def _load_json_object(path: Path, *, label: str) -> dict[str, object]:
    if not path.is_file():
        raise ValueError(f"missing required {label} file: {path.name}")
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"unreadable {label} JSON in {path.name}") from exc
    if not isinstance(loaded, dict):
        raise ValueError(f"{label} must be a JSON object")
    return {str(k): v for k, v in loaded.items()}


def _as_float(value: object, *, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be a number")
    return float(value)


def _as_optional_float(value: object, *, field: str) -> float | None:
    if value is None:
        return None
    return _as_float(value, field=field)


def _as_int(value: object, *, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{field} must be an integer")
    return value


def _as_bool(value: object, *, field: str) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"{field} must be a boolean")
    return value


def _as_str(value: object, *, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value.strip()


def _as_optional_str(value: object, *, field: str) -> str | None:
    if value is None:
        return None
    return _as_str(value, field=field)


def _as_mapping(value: object, *, field: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{field} must be an object")
    return value


def _as_sequence(value: object, *, field: str) -> Sequence[object]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise ValueError(f"{field} must be an array")
    return value


def _parse_caps(
    raw_caps: object,
    *,
    container: Mapping[str, object] | None = None,
    prefix: str,
) -> tuple[float, float, float | None, float | None, float | None, bool]:
    caps = _as_mapping(raw_caps, field=f"{prefix}.anti_bloat_caps")
    c_cap = _as_float(
        caps.get("c_without_paired_public_evidence_max"),
        field=f"{prefix}.anti_bloat_caps.c_without_paired_public_evidence_max",
    )
    d_cap = _as_float(
        caps.get("d_when_default_off_max"),
        field=f"{prefix}.anti_bloat_caps.d_when_default_off_max",
    )
    b_dual_stack_ci_cap = _as_optional_float(
        caps.get("b_when_dual_stack_or_ci_over_budget_max"),
        field=f"{prefix}.anti_bloat_caps.b_when_dual_stack_or_ci_over_budget_max",
    )
    c_regression_cap = _as_optional_float(
        caps.get("c_when_kv_cache_or_control_tax_regression_max"),
        field=f"{prefix}.anti_bloat_caps.c_when_kv_cache_or_control_tax_regression_max",
    )
    b_held_out_max = _as_optional_float(
        caps.get("b_without_held_out_verify_tree_attestation_max"),
        field=f"{prefix}.anti_bloat_caps.b_without_held_out_verify_tree_attestation_max",
    )
    b_held_out_alias = _as_optional_float(
        caps.get("b_held_out_verify_tree_cap"),
        field=f"{prefix}.anti_bloat_caps.b_held_out_verify_tree_cap",
    )
    if (
        b_held_out_max is not None
        and b_held_out_alias is not None
        and abs(b_held_out_max - b_held_out_alias) > 1e-6
    ):
        raise ValueError(
            f"{prefix}.anti_bloat_caps conflicting held-out VerifyTree B caps"
        )
    b_held_out_verify_tree_cap = (
        b_held_out_max if b_held_out_max is not None else b_held_out_alias
    )

    cap_require = caps.get("require_held_out_verify_tree_attestation")
    top_require = (
        container.get("require_held_out_verify_tree_attestation")
        if container is not None
        else None
    )
    cap_require_bool = (
        _as_bool(
            cap_require,
            field=f"{prefix}.anti_bloat_caps.require_held_out_verify_tree_attestation",
        )
        if cap_require is not None
        else None
    )
    top_require_bool = (
        _as_bool(
            top_require,
            field=f"{prefix}.require_held_out_verify_tree_attestation",
        )
        if top_require is not None
        else None
    )
    if (
        cap_require_bool is not None
        and top_require_bool is not None
        and cap_require_bool != top_require_bool
    ):
        raise ValueError(
            f"{prefix} conflicting require_held_out_verify_tree_attestation flags"
        )
    require_held_out = bool(
        top_require_bool if top_require_bool is not None else cap_require_bool
    )
    if require_held_out and b_held_out_verify_tree_cap is None:
        b_held_out_verify_tree_cap = _DEFAULT_HELD_OUT_VERIFY_TREE_B_CAP
    return (
        c_cap,
        d_cap,
        b_dual_stack_ci_cap,
        c_regression_cap,
        b_held_out_verify_tree_cap,
        require_held_out,
    )


def _parse_archived_rubric_snapshot(
    snapshot: Mapping[str, object],
    *,
    expected_rubric_version: str,
    canonical_battleline_domains: Mapping[str, str],
    canonical_domain_battlelines: Mapping[str, Sequence[str]],
    prefix: str,
) -> _RubricSpec:
    if snapshot.get("schema_version") != RUBRIC_SNAPSHOT_SCHEMA_VERSION:
        raise ValueError(
            f"{prefix}.schema_version must be {RUBRIC_SNAPSHOT_SCHEMA_VERSION}"
        )
    rubric_version = _as_str(
        snapshot.get("rubric_version"), field=f"{prefix}.rubric_version"
    )
    if rubric_version != expected_rubric_version:
        raise ValueError(
            f"{prefix}.rubric_version mismatch: expected {expected_rubric_version!r}, "
            f"got {rubric_version!r}"
        )
    effective_from = _as_optional_str(
        snapshot.get("effective_from_series"),
        field=f"{prefix}.effective_from_series",
    )
    if effective_from is not None:
        parse_semver_tuple(effective_from)
    superseded_by = _as_optional_str(
        snapshot.get("superseded_by"),
        field=f"{prefix}.superseded_by",
    )
    superseded_from = _as_optional_str(
        snapshot.get("superseded_from_series"),
        field=f"{prefix}.superseded_from_series",
    )
    if superseded_from is not None:
        parse_semver_tuple(superseded_from)
    retained_through = _as_optional_str(
        snapshot.get("retained_through_series"),
        field=f"{prefix}.retained_through_series",
    )
    if retained_through is not None:
        parse_semver_tuple(retained_through)

    weights_map = _as_mapping(
        snapshot.get("domain_weights"), field=f"{prefix}.domain_weights"
    )
    weights: dict[str, float] = {}
    for did in _EXPECTED_DOMAIN_IDS:
        weights[did] = _as_float(
            weights_map.get(did), field=f"{prefix}.domain_weights.{did}"
        )
    if abs(sum(weights.values()) - 1.0) > 1e-6:
        raise ValueError(f"{prefix} domain weights must sum to 1.0")

    (
        c_cap,
        d_cap,
        b_dual_stack_ci_cap,
        c_regression_cap,
        b_held_out_verify_tree_cap,
        require_held_out_verify_tree_attestation,
    ) = _parse_caps(
        snapshot.get("anti_bloat_caps"), container=snapshot, prefix=prefix
    )
    raw_ids = [
        _as_str(item, field=f"{prefix}.battleline_ids")
        for item in _as_sequence(
            snapshot.get("battleline_ids"), field=f"{prefix}.battleline_ids"
        )
    ]
    if set(raw_ids) != set(canonical_battleline_domains) or len(raw_ids) != 41:
        raise ValueError(f"{prefix}.battleline_ids must match the 41 canonical battlelines")

    raw_tiers = _as_mapping(
        snapshot.get("battleline_target_generation_major"),
        field=f"{prefix}.battleline_target_generation_major",
    )
    battleline_meta: dict[str, tuple[str, int]] = {}
    for bid, did in canonical_battleline_domains.items():
        tier = _as_int(
            raw_tiers.get(bid),
            field=f"{prefix}.battleline_target_generation_major.{bid}",
        )
        battleline_meta[bid] = (did, tier)

    return _RubricSpec(
        rubric_version=rubric_version,
        effective_from_series=effective_from,
        weights=weights,
        battleline_meta=battleline_meta,
        domain_battlelines={
            did: list(ids) for did, ids in canonical_domain_battlelines.items()
        },
        c_cap=c_cap,
        d_cap=d_cap,
        b_dual_stack_ci_cap=b_dual_stack_ci_cap,
        c_regression_cap=c_regression_cap,
        b_held_out_verify_tree_cap=b_held_out_verify_tree_cap,
        require_held_out_verify_tree_attestation=(
            require_held_out_verify_tree_attestation
        ),
        superseded_by=superseded_by,
        superseded_from_series=superseded_from,
        retained_through_series=retained_through,
    )


def _validate_horizon(
    horizon: Mapping[str, object],
) -> tuple[
    _RubricSpec,
    dict[str, _RubricSpec],
    dict[int, list[str]],
]:
    if horizon.get("schema_version") != HORIZON_SCHEMA_VERSION:
        raise ValueError(f"horizon.schema_version must be {HORIZON_SCHEMA_VERSION}")
    rubric_version = _as_str(
        horizon.get("rubric_version", "rubric_v0"),
        field="horizon.rubric_version",
    )
    effective_from = _as_optional_str(
        horizon.get("effective_from_series"),
        field="horizon.effective_from_series",
    )
    if effective_from is not None:
        parse_semver_tuple(effective_from)

    (
        c_cap,
        d_cap,
        b_dual_stack_ci_cap,
        c_regression_cap,
        b_held_out_verify_tree_cap,
        require_held_out_verify_tree_attestation,
    ) = _parse_caps(
        horizon.get("anti_bloat_caps"), container=horizon, prefix="horizon"
    )
    domains = _as_sequence(horizon.get("domains"), field="horizon.domains")
    weights: dict[str, float] = {}
    battleline_meta: dict[str, tuple[str, int]] = {}
    battleline_domains: dict[str, str] = {}
    domain_battlelines: dict[str, list[str]] = {}
    for raw_domain in domains:
        domain = _as_mapping(raw_domain, field="horizon.domain")
        did = _as_str(domain.get("id"), field="horizon.domain.id")
        weights[did] = _as_float(domain.get("weight"), field=f"horizon.{did}.weight")
        lines = _as_sequence(domain.get("battlelines"), field=f"horizon.{did}.battlelines")
        domain_ids: list[str] = []
        for raw_line in lines:
            line = _as_mapping(raw_line, field=f"horizon.{did}.battleline")
            bid = _as_str(line.get("id"), field="horizon.battleline.id")
            tier = _as_int(
                line.get("target_generation_major"),
                field=f"horizon.{bid}.target_generation_major",
            )
            if bid in battleline_meta:
                raise ValueError(f"duplicate battleline id in horizon: {bid}")
            battleline_meta[bid] = (did, tier)
            battleline_domains[bid] = did
            domain_ids.append(bid)
        domain_battlelines[did] = domain_ids

    if tuple(weights.keys()) != _EXPECTED_DOMAIN_IDS:
        raise ValueError("horizon.domains must define D1..D8 in order")
    if abs(sum(weights.values()) - 1.0) > 1e-6:
        raise ValueError("horizon domain weights must sum to 1.0")
    if len(battleline_meta) != 41:
        raise ValueError(f"horizon must define 41 battlelines, found {len(battleline_meta)}")

    active_spec = _RubricSpec(
        rubric_version=rubric_version,
        effective_from_series=effective_from,
        weights=weights,
        battleline_meta=battleline_meta,
        domain_battlelines=domain_battlelines,
        c_cap=c_cap,
        d_cap=d_cap,
        b_dual_stack_ci_cap=b_dual_stack_ci_cap,
        c_regression_cap=c_regression_cap,
        b_held_out_verify_tree_cap=b_held_out_verify_tree_cap,
        require_held_out_verify_tree_attestation=(
            require_held_out_verify_tree_attestation
        ),
    )

    archived_specs: dict[str, _RubricSpec] = {}
    raw_archived = horizon.get("archived_rubrics")
    if raw_archived is not None:
        archived_map = _as_mapping(raw_archived, field="horizon.archived_rubrics")
        for archived_key, raw_snap in archived_map.items():
            key_str = _as_str(archived_key, field="horizon.archived_rubrics.key")
            if key_str == rubric_version:
                raise ValueError(
                    f"active rubric {rubric_version!r} must not duplicate in archived_rubrics"
                )
            archived_specs[key_str] = _parse_archived_rubric_snapshot(
                _as_mapping(raw_snap, field=f"horizon.archived_rubrics.{key_str}"),
                expected_rubric_version=key_str,
                canonical_battleline_domains=battleline_domains,
                canonical_domain_battlelines=domain_battlelines,
                prefix=f"horizon.archived_rubrics.{key_str}",
            )

    known_rubrics: dict[str, _RubricSpec] = {
        **archived_specs,
        active_spec.rubric_version: active_spec,
    }
    for key_str, arch_spec in archived_specs.items():
        if arch_spec.superseded_by is not None:
            successor = known_rubrics.get(arch_spec.superseded_by)
            if successor is None:
                raise ValueError(
                    f"horizon.archived_rubrics.{key_str}.superseded_by references "
                    f"unknown rubric {arch_spec.superseded_by!r}"
                )
            if (
                arch_spec.superseded_from_series is not None
                and successor.effective_from_series is not None
                and parse_semver_tuple(arch_spec.superseded_from_series)[:2]
                != parse_semver_tuple(successor.effective_from_series)[:2]
            ):
                raise ValueError(
                    f"horizon.archived_rubrics.{key_str}.superseded_from_series "
                    f"({arch_spec.superseded_from_series!r}) must match "
                    f"{successor.rubric_version}.effective_from_series "
                    f"({successor.effective_from_series!r})"
                )

    exit_gates_by_major: dict[int, list[str]] = {}
    for raw_gen in _as_sequence(horizon.get("generations"), field="horizon.generations"):
        gen = _as_mapping(raw_gen, field="horizon.generation")
        major = _as_int(gen.get("major"), field="horizon.generation.major")
        gate_ids: list[str] = []
        for raw_gate in _as_sequence(
            gen.get("exit_gates", []), field=f"horizon.generation.{major}.exit_gates"
        ):
            gate = _as_mapping(raw_gate, field="horizon.exit_gate")
            gate_ids.append(_as_str(gate.get("id"), field="horizon.exit_gate.id"))
        exit_gates_by_major[major] = gate_ids

    return active_spec, archived_specs, exit_gates_by_major


def _rubric_start_series(spec: _RubricSpec) -> tuple[int, int]:
    if spec.effective_from_series is None:
        return (0, 0)
    return parse_semver_tuple(spec.effective_from_series)[:2]


def _resolve_authorized_rubric_for_version(
    expected_version: str,
    *,
    active_spec: _RubricSpec,
    archived_specs: Mapping[str, _RubricSpec],
) -> _RubricSpec | None:
    target_series = parse_semver_tuple(expected_version)[:2]
    ordered_specs = sorted(
        [active_spec, *archived_specs.values()],
        key=lambda item: (_rubric_start_series(item), item.rubric_version),
    )
    earliest_spec = ordered_specs[0]
    eligible: list[_RubricSpec] = []
    for spec in ordered_specs:
        start_series = _rubric_start_series(spec)
        started = start_series <= target_series or (
            spec is earliest_spec
            and target_series < (2, 3)
            and start_series <= (2, 3)
        )
        if not started:
            continue
        if (
            spec.superseded_from_series is not None
            and parse_semver_tuple(spec.superseded_from_series)[:2] <= target_series
        ):
            continue
        if any(
            other is not spec
            and _rubric_start_series(other) <= target_series
            and _rubric_start_series(other) > start_series
            for other in ordered_specs
        ):
            continue
        eligible.append(spec)
    return eligible[-1] if eligible else None


def _resolve_rubric_for_evaluation(
    evaluation: Mapping[str, object],
    *,
    active_spec: _RubricSpec,
    archived_specs: Mapping[str, _RubricSpec],
    expected_version: str,
    issues: list[str],
) -> _RubricSpec | None:
    eval_rubric = _as_str(
        evaluation.get("rubric_version", "rubric_v0"),
        field="evaluation.rubric_version",
    )
    known_specs: dict[str, _RubricSpec] = {
        **archived_specs,
        active_spec.rubric_version: active_spec,
    }
    declared_spec = known_specs.get(eval_rubric)
    if declared_spec is None:
        issues.append(f"unknown_rubric_version:{eval_rubric}")
        return None

    target_series = parse_semver_tuple(expected_version)[:2]
    authorized_spec = _resolve_authorized_rubric_for_version(
        expected_version,
        active_spec=active_spec,
        archived_specs=archived_specs,
    )
    if authorized_spec is None:
        if (
            declared_spec.effective_from_series is not None
            and _rubric_start_series(declared_spec) > target_series
        ):
            issues.append(
                f"premature_rubric_version:{eval_rubric}:"
                f"effective_from_{declared_spec.effective_from_series}"
            )
        else:
            issues.append(
                f"no_authorized_rubric_for_series:{target_series[0]}.{target_series[1]}"
            )
        return None

    if eval_rubric != authorized_spec.rubric_version:
        if (
            declared_spec.effective_from_series is not None
            and _rubric_start_series(declared_spec) > target_series
        ):
            issues.append(
                f"premature_rubric_version:{eval_rubric}:"
                f"effective_from_{declared_spec.effective_from_series}:"
                f"expected_{authorized_spec.rubric_version}"
            )
        else:
            issues.append(
                f"stale_rubric_version:{eval_rubric}:expected_{authorized_spec.rubric_version}"
            )
    return authorized_spec


def _validate_domain_map(
    raw_scores: object,
    *,
    weights: Mapping[str, float],
    reported_total: float,
    label: str,
    issues: list[str],
) -> dict[str, float]:
    scores_map = _as_mapping(raw_scores, field=f"{label}.domain_scores")
    normalized: dict[str, float] = {}
    for did in _EXPECTED_DOMAIN_IDS:
        val = _as_float(scores_map.get(did), field=f"{label}.domain_scores.{did}")
        if val < 0.0 or val > 100.0:
            issues.append(f"{label}_domain_out_of_range:{did}")
        normalized[did] = val
    computed_total = round(
        sum(normalized[did] * weights[did] for did in _EXPECTED_DOMAIN_IDS), 1
    )
    if abs(computed_total - reported_total) > 0.1:
        issues.append(
            f"{label}_weighted_total_mismatch:expected_{computed_total}_got_{reported_total}"
        )
    return normalized


def _contains_private_verify_tree_text(value: object) -> bool:
    if isinstance(value, Mapping):
        return any(
            _contains_private_verify_tree_text(k)
            or _contains_private_verify_tree_text(v)
            for k, v in value.items()
        )
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)):
        return any(_contains_private_verify_tree_text(item) for item in value)
    if not isinstance(value, str):
        return False
    return (
        find_public_safe_local_path(value) is not None
        or _PRIVATE_SUITE_REF_RE.search(value) is not None
        or find_private_text_match(value) is not None
    )


def _is_safe_attestation_token(value: object) -> bool:
    if not isinstance(value, str):
        return False
    text = value.strip()
    if not text or ".." in text:
        return False
    if _SAFE_ATTESTATION_TOKEN_RE.fullmatch(text) is None:
        return False
    return not _contains_private_verify_tree_text(text)


def _is_valid_iso_timestamp(value: object) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    text = value.strip()
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return False
    return parsed.tzinfo is not None


@dataclass(frozen=True)
class _HeldOutVerifyTreeAttestationCheck:
    qualified: bool
    errors: list[str]
    qualification_issues: list[str]


def _inspect_held_out_verify_tree_attestation(
    raw_attestation: object,
    *,
    expected_commit: str | None = None,
) -> _HeldOutVerifyTreeAttestationCheck:
    """Separate hard structural/public-safe errors from passing qualification status."""
    if not isinstance(raw_attestation, Mapping):
        return _HeldOutVerifyTreeAttestationCheck(
            qualified=False,
            errors=["held_out_verify_tree_attestation_must_be_object"],
            qualification_issues=[],
        )

    errors: list[str] = []
    qualification_issues: list[str] = []
    private_leak = _contains_private_verify_tree_text(raw_attestation)
    if not private_leak:
        try:
            validate_public_safe_value(
                raw_attestation, path="held_out_verify_tree_attestation"
            )
        except ValueError:
            private_leak = True
    if private_leak:
        errors.append("held_out_verify_tree_attestation_private_content")

    unknown = sorted(
        str(key)
        for key in raw_attestation
        if str(key) not in _HELD_OUT_VERIFY_TREE_ATTESTATION_FIELDS
    )
    if unknown:
        errors.append(
            f"held_out_verify_tree_attestation_unexpected_fields:{','.join(unknown)}"
        )

    missing = sorted(
        field
        for field in _HELD_OUT_VERIFY_TREE_ATTESTATION_FIELDS
        if field not in raw_attestation
    )
    if missing:
        errors.append(
            f"held_out_verify_tree_attestation_missing_fields:{','.join(missing)}"
        )

    if (
        "schema_version" in raw_attestation
        and raw_attestation.get("schema_version")
        != HELD_OUT_VERIFY_TREE_ATTESTATION_SCHEMA_VERSION
    ):
        errors.append("held_out_verify_tree_attestation_invalid_schema_version")

    if "pack_id" in raw_attestation and not _is_safe_attestation_token(
        raw_attestation.get("pack_id")
    ):
        errors.append("held_out_verify_tree_attestation_invalid_pack_id")

    if "tier" in raw_attestation and not _is_safe_attestation_token(
        raw_attestation.get("tier")
    ):
        errors.append("held_out_verify_tree_attestation_invalid_tier")

    if "candidate_core_sha" in raw_attestation:
        raw_core_sha = raw_attestation.get("candidate_core_sha")
        if (
            not isinstance(raw_core_sha, str)
            or _HEX_SHA_RE.fullmatch(raw_core_sha.strip().lower()) is None
        ):
            errors.append(
                "held_out_verify_tree_attestation_invalid_candidate_core_sha"
            )
        elif (
            expected_commit is not None
            and raw_core_sha.strip().lower() != expected_commit.strip().lower()
        ):
            qualification_issues.append(
                "held_out_verify_tree_attestation_commit_mismatch"
            )

    if "pinned_tree_sha" in raw_attestation:
        raw_tree_sha = raw_attestation.get("pinned_tree_sha")
        if (
            not isinstance(raw_tree_sha, str)
            or _HEX_SHA_RE.fullmatch(raw_tree_sha.strip().lower()) is None
        ):
            errors.append(
                "held_out_verify_tree_attestation_invalid_pinned_tree_sha"
            )

    for digest_field in ("manifest_sha256", "attestation_sha256"):
        if digest_field in raw_attestation:
            raw_digest = raw_attestation.get(digest_field)
            if (
                not isinstance(raw_digest, str)
                or BARE_SHA256_PATTERN.fullmatch(raw_digest) is None
            ):
                errors.append(
                    f"held_out_verify_tree_attestation_invalid_{digest_field}"
                )

    for count_field in ("passed_count", "failed_count", "skipped_count"):
        if count_field in raw_attestation:
            raw_count = raw_attestation.get(count_field)
            if isinstance(raw_count, bool) or not isinstance(raw_count, int) or raw_count < 0:
                errors.append(
                    f"held_out_verify_tree_attestation_invalid_{count_field}"
                )

    if "exit_code" in raw_attestation:
        raw_exit = raw_attestation.get("exit_code")
        if isinstance(raw_exit, bool) or not isinstance(raw_exit, int):
            errors.append("held_out_verify_tree_attestation_invalid_exit_code")

    if "generated_at" in raw_attestation and not _is_valid_iso_timestamp(
        raw_attestation.get("generated_at")
    ):
        errors.append("held_out_verify_tree_attestation_invalid_generated_at")

    exit_code_val = raw_attestation.get("exit_code")
    failed_count_val = raw_attestation.get("failed_count")
    if (
        not isinstance(exit_code_val, bool)
        and isinstance(exit_code_val, int)
        and not isinstance(failed_count_val, bool)
        and isinstance(failed_count_val, int)
        and failed_count_val >= 0
        and (exit_code_val != 0 or failed_count_val != 0)
    ):
        qualification_issues.append("held_out_verify_tree_attestation_failed")

    deduped_errors = sorted(set(errors))
    deduped_qualification = sorted(set(qualification_issues))
    return _HeldOutVerifyTreeAttestationCheck(
        qualified=(not deduped_errors and not deduped_qualification),
        errors=deduped_errors,
        qualification_issues=deduped_qualification,
    )


def validate_held_out_verify_tree_attestation(
    raw_attestation: object,
    *,
    expected_commit: str | None = None,
) -> tuple[bool, list[str]]:
    """Validate whether a public-safe held_out_verify_tree_attestation_v0 receipt qualifies."""
    check = _inspect_held_out_verify_tree_attestation(
        raw_attestation, expected_commit=expected_commit
    )
    return check.qualified, sorted(set([*check.errors, *check.qualification_issues]))


def _extract_held_out_verify_tree_attestation(
    evaluation: Mapping[str, object],
    *,
    issues: list[str],
) -> tuple[bool, object | None]:
    top_val = evaluation.get("held_out_verify_tree_attestation")
    top_present = top_val is not None
    qual = evaluation.get("qualification_evidence")
    qual_val = (
        qual.get("held_out_verify_tree_attestation")
        if isinstance(qual, Mapping)
        else None
    )
    qual_present = qual_val is not None

    if top_present and qual_present and top_val != qual_val:
        issues.append("conflicting_held_out_verify_tree_attestation")
        return True, None
    if top_present:
        return True, top_val
    if qual_present:
        return True, qual_val
    return False, None


def _validate_battlelines(
    evaluation: Mapping[str, object],
    *,
    spec: _RubricSpec,
    a_domains: Mapping[str, float],
    candidate_major: int,
    issues: list[str],
    has_valid_held_out_attestation: bool = False,
    enforce_held_out_attestation_cap: bool = True,
) -> None:
    raw_lines = _as_sequence(evaluation.get("battlelines"), field="evaluation.battlelines")
    seen_scores: dict[str, float] = {}
    benchmark_uplift_claimed = _as_bool(
        _as_mapping(
            evaluation.get("qualification_evidence"),
            field="evaluation.qualification_evidence",
        ).get("claims_net_benchmark_uplift"),
        field="evaluation.qualification_evidence.claims_net_benchmark_uplift",
    )
    for raw_line in raw_lines:
        line = _as_mapping(raw_line, field="evaluation.battleline")
        bid = _as_str(line.get("id"), field="evaluation.battleline.id")
        if bid not in spec.battleline_meta:
            issues.append(f"unknown_battleline:{bid}")
            continue
        if bid in seen_scores:
            issues.append(f"duplicate_battleline:{bid}")
            continue
        dims = _as_mapping(line.get("dimensions"), field=f"battlelines.{bid}.dimensions")
        dim_values = {
            key: _as_float(dims.get(key), field=f"battlelines.{bid}.dimensions.{key}")
            for key in _DIMENSION_KEYS
        }
        for key, val in dim_values.items():
            if val < 0.0 or val > 25.0:
                issues.append(f"dimension_out_of_range:{bid}:{key}")
        score = _as_float(line.get("score"), field=f"battlelines.{bid}.score")
        expected_score = round(sum(dim_values.values()), 1)
        if abs(expected_score - score) > 0.1:
            issues.append(f"battleline_sum_mismatch:{bid}")
        paired = _as_bool(
            line.get("paired_public_evidence"),
            field=f"battlelines.{bid}.paired_public_evidence",
        )
        default_off = _as_bool(
            line.get("default_off"),
            field=f"battlelines.{bid}.default_off",
        )
        if not paired and dim_values["C"] > spec.c_cap:
            issues.append(f"c_cap_exceeded_without_paired_evidence:{bid}")
        if default_off and dim_values["D"] > spec.d_cap:
            issues.append(f"d_cap_exceeded_when_default_off:{bid}")
        if spec.b_dual_stack_ci_cap is not None:
            raw_dual_stack = line.get("dual_stack_or_ci_over_budget")
            if raw_dual_stack is None:
                issues.append(f"missing_dual_stack_or_ci_over_budget_flag:{bid}")
            elif (
                _as_bool(
                    raw_dual_stack,
                    field=f"battlelines.{bid}.dual_stack_or_ci_over_budget",
                )
                and dim_values["B"] > spec.b_dual_stack_ci_cap
            ):
                issues.append(f"b_cap_exceeded_when_dual_stack_or_ci_over_budget:{bid}")
        if spec.c_regression_cap is not None:
            raw_kv_regression = line.get("kv_cache_or_control_tax_regression")
            if raw_kv_regression is None:
                issues.append(f"missing_kv_cache_or_control_tax_regression_flag:{bid}")
            elif (
                _as_bool(
                    raw_kv_regression,
                    field=f"battlelines.{bid}.kv_cache_or_control_tax_regression",
                )
                and dim_values["C"] > spec.c_regression_cap
            ):
                issues.append(f"c_cap_exceeded_when_kv_cache_or_control_tax_regression:{bid}")
        if (
            enforce_held_out_attestation_cap
            and spec.b_held_out_verify_tree_cap is not None
            and not has_valid_held_out_attestation
            and dim_values["B"] > spec.b_held_out_verify_tree_cap
        ):
            issues.append(
                f"b_cap_exceeded_without_held_out_verify_tree_attestation:{bid}"
            )
        if bid == "7.2" and not benchmark_uplift_claimed:
            if paired or dim_values["C"] > spec.c_cap:
                issues.append("benchmark_uplift_claim_inconsistent:7.2")
        seen_scores[bid] = score

    missing = sorted(set(spec.battleline_meta) - set(seen_scores))
    if missing:
        issues.append(f"missing_battlelines:{','.join(missing[:5])}")
        return

    for did in _EXPECTED_DOMAIN_IDS:
        ids = spec.domain_battlelines[did]
        mean_a = round(sum(seen_scores[bid] for bid in ids) / len(ids), 1)
        if abs(mean_a - a_domains[did]) > 0.1:
            issues.append(f"domain_a_average_mismatch:{did}")

    b_scale = _as_mapping(evaluation.get("b_scale"), field="evaluation.b_scale")
    b_reported = _as_float(b_scale.get("score"), field="evaluation.b_scale.score")
    b_major = _as_int(
        b_scale.get("generation_major"), field="evaluation.b_scale.generation_major"
    )
    if b_major != candidate_major:
        issues.append("b_scale_generation_major_mismatch")
    b_domains = _validate_domain_map(
        b_scale.get("domain_scores"),
        weights=spec.weights,
        reported_total=b_reported,
        label="b_scale",
        issues=issues,
    )
    core_count = 0
    for did in _EXPECTED_DOMAIN_IDS:
        core_ids = [
            bid
            for bid in spec.domain_battlelines[did]
            if spec.battleline_meta[bid][1] <= candidate_major
        ]
        core_count += len(core_ids)
        if core_ids:
            mean_b = round(sum(seen_scores[bid] for bid in core_ids) / len(core_ids), 1)
            if abs(mean_b - b_domains[did]) > 0.1:
                issues.append(f"domain_b_average_mismatch:{did}")
    if _as_int(b_scale.get("battleline_count"), field="b_scale.battleline_count") != core_count:
        issues.append("b_scale_battleline_count_mismatch")


def _validate_source_and_git(
    evaluation: Mapping[str, object],
    *,
    expected_version: str,
    candidate_source: Mapping[str, object] | None,
    tag_repo: Path | None,
    tag_objects: Mapping[tuple[str, str], str] | None,
    enforce_clean_gate: bool,
    issues: list[str],
) -> None:
    source = _as_mapping(evaluation.get("source"), field="evaluation.source")
    pkg_ver = _as_str(source.get("package_version"), field="evaluation.source.package_version")
    tag = _as_str(source.get("version_tag"), field="evaluation.source.version_tag")
    commit = _as_str(source.get("git_commit"), field="evaluation.source.git_commit").lower()
    tree = _as_str(source.get("git_tree"), field="evaluation.source.git_tree").lower()
    if not _HEX_SHA_RE.fullmatch(commit) or not _HEX_SHA_RE.fullmatch(tree):
        issues.append("invalid_git_object_id")
    if pkg_ver != expected_version:
        issues.append("evaluation_package_version_mismatch")
    if tag != f"v{pkg_ver}":
        issues.append("evaluation_version_tag_mismatch")

    mode = _as_str(evaluation.get("evaluation_mode"), field="evaluation.evaluation_mode")
    if mode not in _EVALUATION_MODES:
        issues.append(f"invalid_evaluation_mode:{mode}")
    semver = _as_mapping(evaluation.get("semver"), field="evaluation.semver")
    parsed = parse_semver_tuple(pkg_ver)
    if (
        _as_int(semver.get("major"), field="semver.major"),
        _as_int(semver.get("minor"), field="semver.minor"),
        _as_int(semver.get("patch"), field="semver.patch"),
    ) != parsed:
        issues.append("semver_object_mismatch")

    if enforce_clean_gate:
        if mode != "release_gate_qualified":
            issues.append("release_gate_requires_qualified_mode")
        qual_evidence = _as_mapping(
            evaluation.get("qualification_evidence"),
            field="evaluation.qualification_evidence",
        )
        if (
            qual_evidence.get("receipt_schema_version")
            != "exact_release_commit_qualification_receipt_v0"
        ):
            issues.append("missing_exact_release_receipt_schema")
        if _as_bool(source.get("git_dirty"), field="evaluation.source.git_dirty"):
            issues.append("evaluation_source_git_dirty")

    if candidate_source is not None:
        for key in ("git_commit", "git_tree", "package_version", "version_tag"):
            if source.get(key) != candidate_source.get(key):
                issues.append(f"candidate_source_mismatch:{key}")
        if enforce_clean_gate and candidate_source.get("git_dirty") is True:
            issues.append("candidate_source_git_dirty")

    if tag_repo is not None:
        objects = tag_objects if tag_objects is not None else _git_tag_objects(tag_repo, [tag])
        for kind, expected in (("commit", commit), ("tree", tree)):
            if objects.get((tag, kind)) != expected:
                issues.append(f"git_tag_{kind}_mismatch:{tag}")


def _git_tag_objects(repo_root: Path, tags: Sequence[str]) -> dict[tuple[str, str], str]:
    """Resolve both peeled IDs in one Git process per audit, never across audits."""
    # Only version tags can enter the line-delimited batch protocol.
    keys = [
        (tag, kind)
        for tag in tags if tag.startswith("v") and _SEMVER_RE.fullmatch(tag[1:])
        for kind in ("commit", "tree")
    ]
    proc = subprocess.run(
        ["git", "-C", str(repo_root), "cat-file", "--batch-check=%(objectname)"],
        input="".join(f"refs/tags/{tag}^{{{kind}}}\n" for tag, kind in keys),
        capture_output=True, text=True, encoding="utf-8", check=False,
    )
    rows = proc.stdout.splitlines()
    if proc.returncode or len(rows) != len(keys):
        return {}
    # A missing object still occupies its own row.
    return {key: oid for key, oid in zip(keys, rows, strict=True) if _HEX_SHA_RE.fullmatch(oid)}


def _validate_major_promotion_gate(
    evaluation: Mapping[str, object],
    *,
    prior_major: int,
    candidate_major: int,
    exit_gates_by_major: Mapping[int, Sequence[str]],
    issues: list[str],
) -> None:
    gate_obj = evaluation.get("major_promotion_gate")
    if not isinstance(gate_obj, Mapping):
        issues.append("missing_major_promotion_gate")
        return
    if _as_int(gate_obj.get("from_major"), field="major_promotion_gate.from_major") != prior_major:
        issues.append("major_promotion_gate_from_major_mismatch")
    if _as_int(gate_obj.get("to_major"), field="major_promotion_gate.to_major") != candidate_major:
        issues.append("major_promotion_gate_to_major_mismatch")
    migration = gate_obj.get("breaking_migration_contract")
    if not isinstance(migration, Mapping) or migration.get("verified") is not True:
        issues.append("breaking_migration_contract_unverified")

    recorded: dict[str, Mapping[str, object]] = {}
    for raw_item in _as_sequence(
        gate_obj.get("exit_gates"), field="major_promotion_gate.exit_gates"
    ):
        item = _as_mapping(raw_item, field="major_promotion_gate.exit_gate")
        gid = _as_str(item.get("id"), field="major_promotion_gate.exit_gate.id")
        recorded[gid] = item

    for required_id in exit_gates_by_major.get(prior_major, ()):
        entry = recorded.get(required_id)
        if entry is None or entry.get("met") is not True:
            issues.append(f"major_promotion_gate_unmet:{required_id}")
        elif not isinstance(entry.get("evidence_ref"), str) or not str(entry.get("evidence_ref")).strip():
            issues.append(f"major_promotion_gate_missing_evidence:{required_id}")


def _collect_archive_rubric_parity(
    evaluations_dir: Path,
    *,
    active_spec: _RubricSpec,
    archived_specs: Mapping[str, _RubricSpec],
) -> tuple[dict[str, list[str]], dict[str, _RubricSpec]]:
    """Cross-check horizon.archived_rubrics against evaluations_dir/archive/rubrics/*.json."""
    issues_by_file: dict[str, list[str]] = {}
    disk_specs: dict[str, _RubricSpec] = {}
    canonical_domains = {
        bid: meta[0] for bid, meta in active_spec.battleline_meta.items()
    }
    rubrics_dir = evaluations_dir / "archive" / "rubrics"
    for rubric_id, expected_spec in sorted(archived_specs.items()):
        rel_key = f"archive/rubrics/{rubric_id}.json"
        snap_path = rubrics_dir / f"{rubric_id}.json"
        if not snap_path.is_file():
            issues_by_file[rel_key] = [f"missing_archived_rubric_file:{rubric_id}"]
            continue
        try:
            disk_payload = _load_json_object(snap_path, label=rel_key)
            disk_spec = _parse_archived_rubric_snapshot(
                disk_payload,
                expected_rubric_version=rubric_id,
                canonical_battleline_domains=canonical_domains,
                canonical_domain_battlelines=active_spec.domain_battlelines,
                prefix=rel_key,
            )
        except ValueError as exc:
            issues_by_file[rel_key] = [f"invalid_archived_rubric_snapshot:{exc}"]
            continue
        disk_specs[rubric_id] = disk_spec
        if disk_spec != expected_spec:
            issues_by_file[rel_key] = [f"archived_rubric_parity_mismatch:{rubric_id}"]

    if rubrics_dir.is_dir():
        for extra_path in sorted(rubrics_dir.glob("*.json")):
            stem = extra_path.stem
            if stem not in archived_specs and stem != active_spec.rubric_version:
                rel_key = f"archive/rubrics/{extra_path.name}"
                issues_by_file[rel_key] = [f"unindexed_archived_rubric_file:{stem}"]

    return issues_by_file, disk_specs


def _load_validated_ledger_rubrics(
    evaluations_dir: Path,
) -> tuple[
    dict[str, object],
    _RubricSpec,
    dict[str, _RubricSpec],
    dict[int, list[str]],
    dict[str, list[str]],
    dict[str, _RubricSpec],
]:
    horizon = _load_json_object(evaluations_dir / "horizon.json", label="horizon")
    active_spec, archived_specs, exit_gates_by_major = _validate_horizon(horizon)
    parity_issues_by_file, disk_specs = _collect_archive_rubric_parity(
        evaluations_dir,
        active_spec=active_spec,
        archived_specs=archived_specs,
    )
    return (
        horizon,
        active_spec,
        archived_specs,
        exit_gates_by_major,
        parity_issues_by_file,
        disk_specs,
    )


def _required_archived_rubrics_for_version(
    expected_version: str,
    *,
    resolved_spec: _RubricSpec,
    archived_specs: Mapping[str, _RubricSpec],
) -> list[str]:
    target_series = parse_semver_tuple(expected_version)[:2]
    required: list[str] = []
    for rubric_id in sorted(archived_specs):
        if rubric_id == resolved_spec.rubric_version:
            continue
        arch_spec = archived_specs[rubric_id]
        if arch_spec.retained_through_series is None:
            continue
        through_series = parse_semver_tuple(arch_spec.retained_through_series)[:2]
        if target_series > through_series:
            continue
        if (
            arch_spec.effective_from_series is not None
            and target_series < parse_semver_tuple(arch_spec.effective_from_series)[:2]
        ):
            continue
        required.append(rubric_id)
    return required


def _validate_archived_assessments(
    evaluation: Mapping[str, object],
    *,
    expected_version: str,
    resolved_spec: _RubricSpec,
    archived_specs: Mapping[str, _RubricSpec],
    disk_archived_specs: Mapping[str, _RubricSpec] | None,
    scope: str,
    scope_valid: bool,
    issues: list[str],
) -> None:
    required_rubrics = _required_archived_rubrics_for_version(
        expected_version,
        resolved_spec=resolved_spec,
        archived_specs=archived_specs,
    )
    raw_archived = evaluation.get("archived_assessments")
    if raw_archived is None:
        for rubric_id in required_rubrics:
            issues.append(f"missing_required_archived_assessment:{rubric_id}")
        return
    archived_map = _as_mapping(raw_archived, field="evaluation.archived_assessments")
    for rubric_id in required_rubrics:
        if rubric_id not in archived_map:
            issues.append(f"missing_required_archived_assessment:{rubric_id}")
    for raw_key, raw_entry in archived_map.items():
        rubric_id = _as_str(raw_key, field="evaluation.archived_assessments.key")
        arch_spec = archived_specs.get(rubric_id)
        if arch_spec is None:
            issues.append(f"unknown_archived_assessment_rubric:{rubric_id}")
            continue
        entry = _as_mapping(
            raw_entry, field=f"evaluation.archived_assessments.{rubric_id}"
        )
        specs_to_check = [arch_spec]
        if disk_archived_specs is not None and rubric_id in disk_archived_specs:
            disk_spec = disk_archived_specs[rubric_id]
            if disk_spec != arch_spec:
                specs_to_check.append(disk_spec)

        arch_a = _as_mapping(
            entry.get("a_scale"),
            field=f"archived_assessments.{rubric_id}.a_scale",
        )
        arch_a_reported = _as_float(
            arch_a.get("score"),
            field=f"archived_assessments.{rubric_id}.a_scale.score",
        )
        raw_lines = entry.get("battlelines")
        has_battlelines = (
            raw_lines is not None
            and len(
                _as_sequence(
                    raw_lines,
                    field=f"archived_assessments.{rubric_id}.battlelines",
                )
            )
            > 0
        )
        for spec in specs_to_check:
            sub_issues: list[str] = []
            arch_a_domains = _validate_domain_map(
                arch_a.get("domain_scores"),
                weights=spec.weights,
                reported_total=arch_a_reported,
                label="a_scale",
                issues=sub_issues,
            )
            if has_battlelines:
                arch_b = _as_mapping(
                    entry.get("b_scale"),
                    field=f"archived_assessments.{rubric_id}.b_scale",
                )
                arch_major = _as_int(
                    arch_b.get("generation_major"),
                    field=f"archived_assessments.{rubric_id}.b_scale.generation_major",
                )
                synthetic_eval: dict[str, object] = {
                    "qualification_evidence": evaluation.get("qualification_evidence"),
                    "a_scale": arch_a,
                    "b_scale": arch_b,
                    "battlelines": raw_lines,
                }
                _validate_battlelines(
                    synthetic_eval,
                    spec=spec,
                    a_domains=arch_a_domains,
                    candidate_major=arch_major,
                    issues=sub_issues,
                )
            elif scope_valid and scope == "full_41_battlelines":
                sub_issues.append("missing_battlelines_for_full_scope")
            elif entry.get("b_scale") is not None:
                arch_b = _as_mapping(
                    entry.get("b_scale"),
                    field=f"archived_assessments.{rubric_id}.b_scale",
                )
                arch_b_score = _as_optional_float(
                    arch_b.get("score"),
                    field=f"archived_assessments.{rubric_id}.b_scale.score",
                )
                if arch_b_score is not None:
                    _validate_domain_map(
                        arch_b.get("domain_scores"),
                        weights=spec.weights,
                        reported_total=arch_b_score,
                        label="b_scale",
                        issues=sub_issues,
                    )
            issues.extend(f"archived_{rubric_id}:{item}" for item in sub_issues)


def _validate_evaluation_against_specs(
    evaluation: Mapping[str, object],
    *,
    active_spec: _RubricSpec,
    archived_specs: Mapping[str, _RubricSpec],
    exit_gates_by_major: Mapping[int, Sequence[str]],
    expected_version: str,
    candidate_source: Mapping[str, object] | None = None,
    prior_evaluation: Mapping[str, object] | None = None,
    prior_major_for_gate: int | None = None,
    tag_repo: Path | None = None,
    tag_objects: Mapping[tuple[str, str], str] | None = None,
    enforce_clean_gate: bool = True,
    disk_archived_specs: Mapping[str, _RubricSpec] | None = None,
) -> list[str]:
    issues: list[str] = []
    if evaluation.get("schema_version") != RELEASE_EVALUATION_SCHEMA_VERSION:
        issues.append("invalid_evaluation_schema_version")
        return issues

    status = _as_str(
        evaluation.get("generation_status"), field="evaluation.generation_status"
    )
    if status not in _GENERATION_STATUSES:
        issues.append(f"invalid_generation_status:{status}")

    _validate_source_and_git(
        evaluation,
        expected_version=expected_version,
        candidate_source=candidate_source,
        tag_repo=tag_repo,
        tag_objects=tag_objects,
        enforce_clean_gate=enforce_clean_gate,
        issues=issues,
    )
    expected_commit: str | None = None
    if candidate_source is not None and isinstance(
        candidate_source.get("git_commit"), str
    ):
        cand_sha = str(candidate_source.get("git_commit")).strip().lower()
        if _HEX_SHA_RE.fullmatch(cand_sha):
            expected_commit = cand_sha
    if expected_commit is None:
        raw_source = evaluation.get("source")
        if isinstance(raw_source, Mapping) and isinstance(
            raw_source.get("git_commit"), str
        ):
            src_sha = str(raw_source.get("git_commit")).strip().lower()
            if _HEX_SHA_RE.fullmatch(src_sha):
                expected_commit = src_sha

    has_att_field, raw_att = _extract_held_out_verify_tree_attestation(
        evaluation, issues=issues
    )
    has_valid_held_out_attestation = False
    if has_att_field and raw_att is not None:
        att_check = _inspect_held_out_verify_tree_attestation(
            raw_att, expected_commit=expected_commit
        )
        issues.extend(att_check.errors)
        has_valid_held_out_attestation = att_check.qualified

    resolved_spec = _resolve_rubric_for_evaluation(
        evaluation,
        active_spec=active_spec,
        archived_specs=archived_specs,
        expected_version=expected_version,
        issues=issues,
    )
    if resolved_spec is None:
        return sorted(set(issues))

    specs_to_check = [resolved_spec]
    if disk_archived_specs is not None and resolved_spec.rubric_version in disk_archived_specs:
        disk_spec = disk_archived_specs[resolved_spec.rubric_version]
        if disk_spec != resolved_spec:
            specs_to_check.append(disk_spec)

    a_scale = _as_mapping(evaluation.get("a_scale"), field="evaluation.a_scale")
    a_reported = _as_float(a_scale.get("score"), field="evaluation.a_scale.score")

    if prior_evaluation is not None:
        prior_a = _as_float(
            _as_mapping(prior_evaluation.get("a_scale"), field="prior.a_scale").get("score"),
            field="prior.a_scale.score",
        )
        delta_val = a_scale.get("delta_from_prior")
        if delta_val is None:
            issues.append("missing_delta_from_prior")
        else:
            expected_delta = round(a_reported - prior_a, 1)
            if abs(_as_float(delta_val, field="a_scale.delta_from_prior") - expected_delta) > 0.1:
                issues.append(f"delta_from_prior_mismatch:expected_{expected_delta}")

    scope = _as_str(
        evaluation.get("battleline_breakdown_scope"),
        field="evaluation.battleline_breakdown_scope",
    )
    scope_valid = scope in _BREAKDOWN_SCOPES
    if not scope_valid:
        issues.append(f"invalid_breakdown_scope:{scope}")
    elif enforce_clean_gate and scope != "full_41_battlelines":
        issues.append("clean_gate_requires_full_41_battlelines")

    for spec in specs_to_check:
        a_domains = _validate_domain_map(
            a_scale.get("domain_scores"),
            weights=spec.weights,
            reported_total=a_reported,
            label="a_scale",
            issues=issues,
        )
        if scope_valid and scope == "full_41_battlelines":
            candidate_major = parse_semver_tuple(expected_version)[0]
            _validate_battlelines(
                evaluation,
                spec=spec,
                a_domains=a_domains,
                candidate_major=candidate_major,
                issues=issues,
                has_valid_held_out_attestation=has_valid_held_out_attestation,
            )

    _validate_archived_assessments(
        evaluation,
        expected_version=expected_version,
        resolved_spec=resolved_spec,
        archived_specs=archived_specs,
        disk_archived_specs=disk_archived_specs,
        scope=scope,
        scope_valid=scope_valid,
        issues=issues,
    )

    if prior_major_for_gate is not None:
        candidate_major = parse_semver_tuple(expected_version)[0]
        _validate_major_promotion_gate(
            evaluation,
            prior_major=prior_major_for_gate,
            candidate_major=candidate_major,
            exit_gates_by_major=exit_gates_by_major,
            issues=issues,
        )

    return sorted(set(issues))


def validate_evaluation_document(
    evaluation: Mapping[str, object],
    *,
    horizon: Mapping[str, object],
    expected_version: str,
    candidate_source: Mapping[str, object] | None = None,
    prior_evaluation: Mapping[str, object] | None = None,
    prior_major_for_gate: int | None = None,
    repo_root: Path | None = None,
    verify_git_tags: bool = False,
    enforce_clean_gate: bool = True,
    evaluations_dir: Path | None = None,
) -> list[str]:
    """Validate one release evaluation payload against horizon rules and return issues."""
    active_spec, archived_specs, exit_gates_by_major = _validate_horizon(horizon)
    parity_issues: list[str] = []
    disk_specs: dict[str, _RubricSpec] | None = None
    if evaluations_dir is not None:
        parity_by_file, disk_specs = _collect_archive_rubric_parity(
            evaluations_dir,
            active_spec=active_spec,
            archived_specs=archived_specs,
        )
        parity_issues = [
            item for file_issues in parity_by_file.values() for item in file_issues
        ]
    doc_issues = _validate_evaluation_against_specs(
        evaluation,
        active_spec=active_spec,
        archived_specs=archived_specs,
        exit_gates_by_major=exit_gates_by_major,
        expected_version=expected_version,
        candidate_source=candidate_source,
        prior_evaluation=prior_evaluation,
        prior_major_for_gate=prior_major_for_gate,
        tag_repo=repo_root if verify_git_tags else None,
        enforce_clean_gate=enforce_clean_gate,
        disk_archived_specs=disk_specs,
    )
    return sorted(set([*parity_issues, *doc_issues]))


def _resolve_evaluation_path(
    evaluations_dir: Path,
    *,
    version: str,
    transition_kind: str,
) -> tuple[Path | None, str | None]:
    major, minor, _patch = parse_semver_tuple(version)
    history_dir = evaluations_dir / "history"
    exact_path = history_dir / f"v{version}.json"
    if transition_kind == "patch":
        parent_version = f"{major}.{minor}.0"
        parent_path = history_dir / f"v{parent_version}.json"
        if not parent_path.is_file() and (major, minor) == (0, 1):
            parent_version = "0.1.3"
            parent_path = history_dir / "v0.1.3.json"
        if parent_path.is_file():
            return parent_path, f"v{parent_version}"
        return None, f"v{parent_version}"

    if exact_path.is_file():
        return exact_path, None
    current_path = evaluations_dir / "current.json"
    if current_path.is_file():
        current_data = _load_json_object(current_path, label="current evaluation")
        source = current_data.get("source")
        if isinstance(source, Mapping) and source.get("package_version") == version:
            return current_path, None
    return None, None


def validate_release_evaluation_gate(
    *,
    evaluations_dir: Path,
    candidate_source: Mapping[str, object],
    prior_stable_version: str | None = None,
    evaluation_json: Path | None = None,
    repo_root: Path | None = None,
    verify_git_tags: bool = False,
) -> dict[str, object]:
    """Run the deterministic a/b/c release evaluation gate for a candidate source."""
    candidate_version = _as_str(
        candidate_source.get("package_version"), field="candidate.package_version"
    )
    transition_kind = classify_semver_transition(candidate_version, prior_stable_version)
    (
        _horizon,
        active_spec,
        archived_specs,
        exit_gates_by_major,
        parity_issues_by_file,
        disk_specs,
    ) = _load_validated_ledger_rubrics(evaluations_dir)
    parity_issues = [
        item for file_issues in parity_issues_by_file.values() for item in file_issues
    ]

    if evaluation_json is not None and transition_kind != "patch":
        resolved_path: Path | None = evaluation_json if evaluation_json.is_file() else None
        inherited_tag: str | None = None
    else:
        resolved_path, inherited_tag = _resolve_evaluation_path(
            evaluations_dir,
            version=candidate_version,
            transition_kind=transition_kind,
        )
    if resolved_path is None:
        issue = (
            f"missing_parent_evaluation:{inherited_tag}"
            if transition_kind == "patch"
            else f"missing_release_evaluation:v{candidate_version}"
        )
        return {
            "schema_version": RELEASE_EVALUATION_GATE_RECEIPT_SCHEMA_VERSION,
            "ready": False,
            "transition_kind": transition_kind,
            "candidate_version": candidate_version,
            "prior_stable_version": prior_stable_version,
            "inherited_from": inherited_tag,
            "evaluation_path": None,
            "a_scale_score": None,
            "b_scale_score": None,
            "issues": sorted(set([*parity_issues, issue])),
        }

    evaluation = _load_json_object(resolved_path, label="release evaluation")
    prior_eval: Mapping[str, object] | None = None
    extra_issues: list[str] = []
    if (
        prior_stable_version
        and prior_stable_version.strip()
        and transition_kind in {"major", "minor"}
    ):
        prior_ver = prior_stable_version.strip()
        prior_path, prior_inherited = _resolve_evaluation_path(
            evaluations_dir, version=prior_ver, transition_kind="same"
        )
        if prior_path is None:
            prior_path, prior_inherited = _resolve_evaluation_path(
                evaluations_dir, version=prior_ver, transition_kind="patch"
            )
        if prior_path is not None:
            prior_eval = _load_json_object(prior_path, label="prior stable evaluation")
            prior_expected_ver = (
                prior_inherited.removeprefix("v")
                if prior_inherited is not None
                else prior_ver
            )
            prior_doc_issues = _validate_evaluation_against_specs(
                prior_eval,
                active_spec=active_spec,
                archived_specs=archived_specs,
                exit_gates_by_major=exit_gates_by_major,
                expected_version=prior_expected_ver,
                candidate_source=None,
                prior_evaluation=None,
                prior_major_for_gate=None,
                enforce_clean_gate=parse_semver_tuple(prior_expected_ver) >= (2, 3, 0),
                disk_archived_specs=disk_specs,
            )
            extra_issues.extend(f"prior_evaluation:{item}" for item in prior_doc_issues)
        else:
            extra_issues.append(f"missing_prior_stable_evaluation:v{prior_ver}")

    if transition_kind == "patch":
        parent_version = str(inherited_tag or "").removeprefix("v")
        issues = _validate_evaluation_against_specs(
            evaluation,
            active_spec=active_spec,
            archived_specs=archived_specs,
            exit_gates_by_major=exit_gates_by_major,
            expected_version=parent_version,
            candidate_source=None,
            prior_evaluation=None,
            prior_major_for_gate=None,
            tag_repo=repo_root if verify_git_tags else None,
            enforce_clean_gate=parse_semver_tuple(parent_version) >= (2, 3, 0),
            disk_archived_specs=disk_specs,
        )
    else:
        candidate_major = parse_semver_tuple(candidate_version)[0]
        if transition_kind == "major":
            if prior_stable_version and prior_stable_version.strip():
                prior_major: int | None = parse_semver_tuple(prior_stable_version)[0]
            elif candidate_major > 0:
                prior_major = candidate_major - 1
            else:
                prior_major = None
        else:
            prior_major = None
        issues = _validate_evaluation_against_specs(
            evaluation,
            active_spec=active_spec,
            archived_specs=archived_specs,
            exit_gates_by_major=exit_gates_by_major,
            expected_version=candidate_version,
            candidate_source=candidate_source,
            prior_evaluation=prior_eval,
            prior_major_for_gate=prior_major,
            tag_repo=repo_root if verify_git_tags else None,
            enforce_clean_gate=True,
            disk_archived_specs=disk_specs,
        )
    issues = sorted(set([*parity_issues, *issues, *extra_issues]))

    a_scale = evaluation.get("a_scale")
    b_scale = evaluation.get("b_scale")
    a_score = a_scale.get("score") if isinstance(a_scale, Mapping) else None
    b_score = b_scale.get("score") if isinstance(b_scale, Mapping) else None
    return {
        "schema_version": RELEASE_EVALUATION_GATE_RECEIPT_SCHEMA_VERSION,
        "ready": not issues,
        "transition_kind": transition_kind,
        "candidate_version": candidate_version,
        "prior_stable_version": prior_stable_version,
        "inherited_from": inherited_tag,
        "evaluation_path": resolved_path.name,
        "a_scale_score": a_score,
        "b_scale_score": b_score,
        "issues": issues,
    }


def _validate_horizon_target_generations(
    horizon: Mapping[str, object],
    *,
    active_spec: _RubricSpec,
) -> list[str]:
    issues: list[str] = []
    for raw_gen in _as_sequence(horizon.get("generations"), field="horizon.generations"):
        gen = _as_mapping(raw_gen, field="horizon.generation")
        if "target_battlelines" not in gen:
            continue
        major = _as_int(gen.get("major"), field="horizon.generation.major")
        synthetic_eval: dict[str, object] = {
            "qualification_evidence": {"claims_net_benchmark_uplift": True},
            "a_scale": {
                "score": gen.get("target_a_scale"),
                "domain_scores": gen.get("target_a_domain_scores"),
            },
            "b_scale": {
                "generation_major": major,
                "battleline_count": gen.get("target_b_battleline_count"),
                "score": gen.get("target_b_scale"),
                "domain_scores": gen.get("target_b_domain_scores"),
            },
            "battlelines": gen.get("target_battlelines"),
        }
        gen_issues: list[str] = []
        a_domains = _validate_domain_map(
            gen.get("target_a_domain_scores"),
            weights=active_spec.weights,
            reported_total=_as_float(
                gen.get("target_a_scale"),
                field=f"horizon.generation.{major}.target_a_scale",
            ),
            label=f"horizon_gen_{major}_a_scale",
            issues=gen_issues,
        )
        _validate_battlelines(
            synthetic_eval,
            spec=active_spec,
            a_domains=a_domains,
            candidate_major=major,
            issues=gen_issues,
            enforce_held_out_attestation_cap=False,
        )
        issues.extend(f"horizon_target_gen_{major}:{item}" for item in gen_issues)
    return sorted(set(issues))


def validate_evaluation_ledger_tree(
    evaluations_dir: Path,
    *,
    repo_root: Path | None = None,
    verify_git_tags: bool = False,
) -> dict[str, object]:
    """Validate horizon.json, archived rubrics, all history/*.json, and current.json."""
    (
        horizon,
        active_spec,
        archived_specs,
        exit_gates_by_major,
        parity_issues_by_file,
        disk_specs,
    ) = _load_validated_ledger_rubrics(evaluations_dir)
    history_dir = evaluations_dir / "history"
    history_files = sorted(
        history_dir.glob("v*.json"),
        key=lambda item: parse_semver_tuple(item.stem.removeprefix("v")),
    )
    if not history_files:
        raise ValueError("evaluations/history must contain at least one release evaluation")

    all_issues: dict[str, list[str]] = {}
    horizon_target_issues = _validate_horizon_target_generations(
        horizon, active_spec=active_spec
    )
    if horizon_target_issues:
        all_issues["horizon.json"] = horizon_target_issues
    all_issues.update(parity_issues_by_file)

    prior_eval: Mapping[str, object] | None = None
    tag_repo = repo_root if verify_git_tags else None
    tag_objects = _git_tag_objects(tag_repo, [p.stem for p in history_files]) if tag_repo else None
    for path in history_files:
        version = path.stem.removeprefix("v")
        payload = _load_json_object(path, label=path.name)
        parsed = parse_semver_tuple(version)
        issues = _validate_evaluation_against_specs(
            payload,
            active_spec=active_spec,
            archived_specs=archived_specs,
            exit_gates_by_major=exit_gates_by_major,
            expected_version=version,
            candidate_source=None,
            prior_evaluation=prior_eval,
            prior_major_for_gate=None,
            tag_repo=tag_repo,
            tag_objects=tag_objects,
            enforce_clean_gate=parsed >= (2, 3, 0),
            disk_archived_specs=disk_specs,
        )
        if issues:
            all_issues[path.name] = issues
        prior_eval = payload

    current_path = evaluations_dir / "current.json"
    if current_path.is_file():
        current_payload = _load_json_object(current_path, label="current.json")
        source = _as_mapping(current_payload.get("source"), field="current.source")
        current_ver = _as_str(
            source.get("package_version"), field="current.source.package_version"
        )
        current_issues = _validate_evaluation_against_specs(
            current_payload,
            active_spec=active_spec,
            archived_specs=archived_specs,
            exit_gates_by_major=exit_gates_by_major,
            expected_version=current_ver,
            candidate_source=None,
            prior_evaluation=None,
            prior_major_for_gate=None,
            enforce_clean_gate=parse_semver_tuple(current_ver) >= (2, 3, 0),
            disk_archived_specs=disk_specs,
        )
        if current_issues:
            all_issues["current.json"] = current_issues

    return {
        "schema_version": RELEASE_EVALUATION_GATE_RECEIPT_SCHEMA_VERSION,
        "ready": not all_issues,
        "active_rubric_version": active_spec.rubric_version,
        "history_count": len(history_files),
        "issues_by_file": all_issues,
        "checkout_version": (
            checkout_release_metadata(repo_root)["version"] if repo_root is not None else None
        ),
    }
