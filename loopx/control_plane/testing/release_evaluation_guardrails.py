"""Versioned v2.5+ release guardrails, verifiable paired evidence, and rolling-context validation."""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass

from ..runtime.held_out_verify_tree_attestation import (
    _HEX_SHA_RE,
    _contains_private_verify_tree_text,
)

MINOR_RELEASE_GUARDRAILS_SCHEMA_VERSION = "loopx_minor_release_guardrails_v0"
FORMAL_GUARDRAILS_SERIES = (2, 5, 0)
# The v0 policy may add checks, but cannot drop required journeys.
_REQUIRED_GUARDRAILS = frozenset({
    "zero_state_loss_and_duplicate_side_effects",
    "zero_authority_bypass_and_cross_session_leak",
    "zero_unresolved_p0_and_core_path_p1",
    "upgrade_rollback_and_consecutive_upgrade_from_v245",
    "differential_context_correction_auth_and_raw_recovery",
    "real_multi_agent_steward_closure",
    "independent_workbench_packaged_verification",
    "same_commit_nine_qualifications_and_multi_surface_parity",
})
_BARE_VERSION_REF_RE = re.compile(r"^v?\d+\.\d+\.\d+$")


@dataclass(frozen=True)
class MinorReleaseGuardrailsSpec:
    effective_from_series: str
    a_scale_min: float
    b_scale_min: float
    b_domain_min_d1_to_d6: float
    b_domain_min_d7: float
    non_offsettable_guardrails: tuple[str, ...]


def _as_float(value: object, *, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be a number")
    try:
        number = float(value)
    except OverflowError as exc:
        raise ValueError(f"{field} must be a finite number") from exc
    if not math.isfinite(number):
        raise ValueError(f"{field} must be a finite number")
    return number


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


def _as_mapping(value: object, *, field: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{field} must be an object")
    return value


def _as_sequence(value: object, *, field: str) -> Sequence[object]:
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise ValueError(f"{field} must be an array")
    return value


def is_forbidden_evidence_token(text: str) -> bool:
    lowered = text.strip().lower()
    if not lowered:
        return True
    if _contains_private_verify_tree_text(text) or "file://" in lowered:
        return True
    if "explicit-non-claim" in lowered or "unverified" in lowered:
        return True
    return False


def parse_minor_release_guardrails(
    horizon: Mapping[str, object],
    *,
    parse_semver: Callable[[str], tuple[int, int, int]],
) -> MinorReleaseGuardrailsSpec | None:
    raw = horizon.get("minor_release_guardrails")
    if raw is None:
        return None
    guard = _as_mapping(raw, field="horizon.minor_release_guardrails")
    if guard.get("schema_version") != MINOR_RELEASE_GUARDRAILS_SCHEMA_VERSION:
        raise ValueError(
            "horizon.minor_release_guardrails.schema_version must be "
            f"{MINOR_RELEASE_GUARDRAILS_SCHEMA_VERSION}"
        )
    effective_from = _as_str(
        guard.get("effective_from_series"),
        field="horizon.minor_release_guardrails.effective_from_series",
    )
    parse_semver(effective_from)
    floor = _as_mapping(
        guard.get("admission_floor"),
        field="horizon.minor_release_guardrails.admission_floor",
    )
    non_offsettable = tuple(
        _as_str(item, field="horizon.minor_release_guardrails.non_offsettable_guardrails")
        for item in _as_sequence(
            guard.get("non_offsettable_guardrails"),
            field="horizon.minor_release_guardrails.non_offsettable_guardrails",
        )
    )
    if not non_offsettable:
        raise ValueError(
            "horizon.minor_release_guardrails.non_offsettable_guardrails must be non-empty"
        )
    return MinorReleaseGuardrailsSpec(
        effective_from_series=effective_from,
        a_scale_min=_as_float(
            floor.get("a_scale_min"),
            field="horizon.minor_release_guardrails.admission_floor.a_scale_min",
        ),
        b_scale_min=_as_float(
            floor.get("b_scale_min"),
            field="horizon.minor_release_guardrails.admission_floor.b_scale_min",
        ),
        b_domain_min_d1_to_d6=_as_float(
            floor.get("b_domain_min_d1_to_d6"),
            field="horizon.minor_release_guardrails.admission_floor.b_domain_min_d1_to_d6",
        ),
        b_domain_min_d7=_as_float(
            floor.get("b_domain_min_d7"),
            field="horizon.minor_release_guardrails.admission_floor.b_domain_min_d7",
        ),
        non_offsettable_guardrails=non_offsettable,
    )


def validate_paired_evidence(
    line: Mapping[str, object],
    *,
    bid: str,
    c_value: float,
    c_cap: float,
    paired: bool,
    benchmark_uplift_claimed: bool,
    require_verifiable: bool,
    issues: list[str],
) -> None:
    raw_paired = line.get("paired_evidence")
    needs_verifiable = require_verifiable and c_value > c_cap
    if raw_paired is None:
        if needs_verifiable:
            issues.append(f"missing_verifiable_paired_evidence:{bid}")
        return
    if not isinstance(raw_paired, Mapping):
        issues.append(f"invalid_verifiable_paired_evidence:{bid}")
        return
    required_fields = (
        "baseline_ref",
        "treatment_ref",
        "metric",
        "delta_summary",
        "artifact_ref",
    )
    values: dict[str, str] = {}
    for key in required_fields:
        raw_val = raw_paired.get(key)
        if not isinstance(raw_val, str) or is_forbidden_evidence_token(raw_val):
            issues.append(f"invalid_verifiable_paired_evidence:{bid}")
            return
        values[key] = raw_val.strip()
    if values["baseline_ref"] == values["treatment_ref"]:
        issues.append(f"invalid_verifiable_paired_evidence:{bid}")
        return
    if _BARE_VERSION_REF_RE.fullmatch(values["artifact_ref"]):
        issues.append(f"invalid_verifiable_paired_evidence:{bid}")
        return
    if bid == "7.2" and (needs_verifiable or (paired and benchmark_uplift_claimed)):
        raw_benchmarks = raw_paired.get("benchmark_ids")
        valid_benchmarks = (
            isinstance(raw_benchmarks, Sequence)
            and not isinstance(raw_benchmarks, (str, bytes))
            and len(raw_benchmarks) > 0
            and all(
                isinstance(item, str) and not is_forbidden_evidence_token(item)
                for item in raw_benchmarks
            )
        )
        if (
            raw_paired.get("quiescent_tau_b") is not True
            or raw_paired.get("stop_hook_isolated") is not True
            or not valid_benchmarks
        ):
            issues.append("invalid_verifiable_paired_evidence:7.2")


def validate_public_evidence_refs(
    line: Mapping[str, object],
    *,
    bid: str,
    issues: list[str],
) -> None:
    raw_refs = line.get("evidence_refs")
    if (
        isinstance(raw_refs, (str, bytes))
        or not isinstance(raw_refs, Sequence)
        or len(raw_refs) == 0
        or not all(
            isinstance(item, str)
            and bool(item.strip())
            and not _contains_private_verify_tree_text(item)
            and "file://" not in item.lower()
            for item in raw_refs
        )
    ):
        issues.append(f"invalid_evidence_refs:{bid}")


def validate_rolling_main_context(
    evaluation: Mapping[str, object],
    *,
    weights: Mapping[str, float],
    top_a_score: float,
    top_b_score: float | None,
    candidate_major: int,
    validate_domain_map: Callable[..., dict[str, float]],
    validate_battlelines: Callable[..., tuple[float | None, dict[str, float] | None]],
    issues: list[str],
) -> None:
    raw_ctx = evaluation.get("rolling_main_context")
    if raw_ctx is None:
        return
    if not isinstance(raw_ctx, Mapping):
        issues.append("rolling_main_context:invalid_object")
        return
    sub_issues: list[str] = []
    base_commit = raw_ctx.get("base_main_commit")
    if not isinstance(base_commit, str) or not _HEX_SHA_RE.fullmatch(base_commit.strip().lower()):
        sub_issues.append("invalid_base_main_commit")
    raw_patch = raw_ctx.get("latest_published_patch_release")
    if raw_patch is not None:
        if not isinstance(raw_patch, Mapping):
            sub_issues.append("invalid_latest_published_patch_release")
        else:
            patch_commit = raw_patch.get("git_commit")
            if (
                not isinstance(patch_commit, str)
                or not _HEX_SHA_RE.fullmatch(patch_commit.strip().lower())
            ):
                sub_issues.append("invalid_latest_published_patch_git_commit")

    raw_cal = raw_ctx.get("rubric_v1_calibration")
    if not isinstance(raw_cal, Mapping):
        sub_issues.append("missing_rubric_v1_calibration")
        issues.extend(f"rolling_main_context:{item}" for item in sub_issues)
        return

    try:
        rolling_a = _as_float(
            raw_cal.get("a_scale"), field="rolling_main_context.rubric_v1_calibration.a_scale"
        )
        rolling_b = _as_float(
            raw_cal.get("b_scale"), field="rolling_main_context.rubric_v1_calibration.b_scale"
        )
        rolling_b_count = _as_int(
            raw_cal.get("b_battleline_count"),
            field="rolling_main_context.rubric_v1_calibration.b_battleline_count",
        )
        scope = _as_str(
            raw_cal.get("battleline_breakdown_scope"),
            field="rolling_main_context.rubric_v1_calibration.battleline_breakdown_scope",
        )
        if scope != "full_41_battlelines":
            sub_issues.append(f"invalid_breakdown_scope:{scope}")

        if "delta_vs_v240" in raw_cal and raw_cal.get("delta_vs_v240") is not None:
            reported_delta_a = _as_float(
                raw_cal.get("delta_vs_v240"),
                field="rolling_main_context.rubric_v1_calibration.delta_vs_v240",
            )
            expected_delta_a = round(rolling_a - top_a_score, 1)
            if reported_delta_a != expected_delta_a:
                sub_issues.append(f"delta_vs_v240_mismatch:expected_{expected_delta_a}")
        if (
            top_b_score is not None
            and "b_delta_vs_v240" in raw_cal
            and raw_cal.get("b_delta_vs_v240") is not None
        ):
            reported_delta_b = _as_float(
                raw_cal.get("b_delta_vs_v240"),
                field="rolling_main_context.rubric_v1_calibration.b_delta_vs_v240",
            )
            expected_delta_b = round(rolling_b - top_b_score, 1)
            if reported_delta_b != expected_delta_b:
                sub_issues.append(f"b_delta_vs_v240_mismatch:expected_{expected_delta_b}")

        rolling_a_domains = validate_domain_map(
            raw_cal.get("domain_scores"),
            weights=weights,
            reported_total=rolling_a,
            label="a_scale",
            issues=sub_issues,
        )
        raw_claims = raw_cal.get("claims_net_benchmark_uplift")
        if raw_claims is None:
            qual = evaluation.get("qualification_evidence")
            claims_uplift = (
                bool(qual.get("claims_net_benchmark_uplift"))
                if isinstance(qual, Mapping)
                else False
            )
        else:
            claims_uplift = _as_bool(
                raw_claims,
                field="rolling_main_context.rubric_v1_calibration.claims_net_benchmark_uplift",
            )
        synthetic_rolling: dict[str, object] = {
            "qualification_evidence": {"claims_net_benchmark_uplift": claims_uplift},
            "a_scale": {"score": rolling_a, "domain_scores": raw_cal.get("domain_scores")},
            "b_scale": {
                "generation_major": candidate_major,
                "battleline_count": rolling_b_count,
                "score": rolling_b,
                "domain_scores": raw_cal.get("b_domain_scores"),
            },
            "battlelines": raw_cal.get("battlelines"),
        }
        validate_battlelines(
            synthetic_rolling,
            a_domains=rolling_a_domains,
            candidate_major=candidate_major,
            issues=sub_issues,
            enforce_held_out_attestation_cap=False,
            require_verifiable_paired_evidence=True,
            require_public_evidence_refs=True,
        )
    except ValueError as exc:
        sub_issues.append(f"invalid_calibration:{exc}")

    issues.extend(f"rolling_main_context:{item}" for item in sub_issues)


def validate_series_release_guardrails(
    evaluation: Mapping[str, object],
    *,
    expected_version: str,
    guardrails: MinorReleaseGuardrailsSpec | None,
    parse_semver: Callable[[str], tuple[int, int, int]],
    a_reported: float,
    b_reported: float | None,
    b_domains: Mapping[str, float] | None,
    issues: list[str],
) -> None:
    version = parse_semver(expected_version)
    if version < FORMAL_GUARDRAILS_SERIES:
        return
    if guardrails is None:
        issues.append("missing_minor_release_guardrails")
        return
    if version < parse_semver(guardrails.effective_from_series):
        issues.append("inactive_minor_release_guardrails")
        return

    for missing in sorted(_REQUIRED_GUARDRAILS.difference(guardrails.non_offsettable_guardrails)):
        issues.append(f"incomplete_minor_release_guardrails:{missing}")

    raw_exc = evaluation.get("admission_exception")
    valid_score_exception = False
    if raw_exc is not None:
        if not isinstance(raw_exc, Mapping):
            issues.append("invalid_admission_exception")
        else:
            approved = raw_exc.get("approved_by_owner") is True
            reason = raw_exc.get("reason")
            rem = raw_exc.get("remediation_ref")
            expires = raw_exc.get("expires_at_version")
            fields_ok = (
                approved
                and isinstance(reason, str)
                and bool(reason.strip())
                and not _contains_private_verify_tree_text(reason)
                and isinstance(rem, str)
                and bool(rem.strip())
                and not _contains_private_verify_tree_text(rem)
                and isinstance(expires, str)
                and bool(expires.strip())
            )
            if fields_ok and isinstance(expires, str):
                try:
                    fields_ok = version < parse_semver(expires)
                except ValueError:
                    fields_ok = False
            if fields_ok:
                valid_score_exception = True
            else:
                issues.append("invalid_admission_exception")

    if not valid_score_exception:
        if a_reported < guardrails.a_scale_min:
            issues.append(
                f"a_scale_below_admission_floor:min_{guardrails.a_scale_min}_got_{a_reported}"
            )
        if b_reported is None or b_reported < guardrails.b_scale_min:
            issues.append(
                f"b_scale_below_admission_floor:min_{guardrails.b_scale_min}_got_{b_reported}"
            )
        if b_domains is not None:
            for did in ("D1", "D2", "D3", "D4", "D5", "D6"):
                val = b_domains.get(did)
                if val is None or val < guardrails.b_domain_min_d1_to_d6:
                    issues.append(
                        f"domain_b_below_admission_floor:{did}:min_{guardrails.b_domain_min_d1_to_d6}"
                    )
            d7_val = b_domains.get("D7")
            if d7_val is None or d7_val < guardrails.b_domain_min_d7:
                issues.append(
                    f"domain_b_below_admission_floor:D7:min_{guardrails.b_domain_min_d7}"
                )

    raw_rg = evaluation.get("release_guardrails")
    if not isinstance(raw_rg, Mapping):
        issues.append("missing_release_guardrails")
        return

    for count_field, issue_code in (
        ("unresolved_p0_count", "unresolved_p0_blocker"),
        ("unresolved_core_p1_count", "unresolved_core_p1_blocker"),
    ):
        raw_count = raw_rg.get(count_field)
        if isinstance(raw_count, bool) or not isinstance(raw_count, int) or raw_count < 0:
            issues.append(f"invalid_{count_field}")
        elif raw_count > 0:
            issues.append(issue_code)

    raw_checks = raw_rg.get("checks")
    if not isinstance(raw_checks, Mapping):
        issues.append("missing_release_guardrails_checks")
        return

    for gid in guardrails.non_offsettable_guardrails:
        entry = raw_checks.get(gid)
        if not isinstance(entry, Mapping):
            issues.append(f"release_guardrail_missing:{gid}")
            continue
        if entry.get("met") is not True:
            issues.append(f"release_guardrail_unmet:{gid}")
        ev_ref = entry.get("evidence_ref")
        if (
            not isinstance(ev_ref, str)
            or not ev_ref.strip()
            or is_forbidden_evidence_token(ev_ref)
        ):
            issues.append(f"release_guardrail_missing_evidence:{gid}")
