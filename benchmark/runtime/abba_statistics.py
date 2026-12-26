"""Paired ABBA causal statistics, 8h active-clock qualification, and diversity audit.

Evaluates single-factor checkpoint ABBA campaigns (Auto Fold, Stride, Session
Retrieval, Turn Memory) across heterogeneous benchmark families with strict
scientific and operational gates:

1. **ABBA Order-Effect & Drift Decomposition**:
   - Drift-cancelled paired treatment contrast ``((B1 + B2) - (A1 + A2)) / 2``
     with explicit score-polarity normalization (``higher_is_better`` vs
     ``lower_is_better`` such as VLIW cycle counts).
   - Linear time-drift diagnostics (``A2 - A1``, ``B2 - B1``), non-linear
     carryover asymmetry ``(B1 - A1) - (B2 - A2)``, within-arm spread, and
     signal-to-noise ratio.
2. **Exact Randomization Inference & Honest Sample-Size Reporting**:
   - Exact two-sided paired sign-flip randomization test (``2^k`` enumeration
     for ``k <= 16``, deterministic seeded Monte Carlo for ``k > 16``) plus
     deterministic percentile bootstrap 95% confidence interval.
   - Explicitly flags ``insufficient_n_for_significance`` when ``k < 6``
     (because two-sided ``2 / 2^5 = 0.0625 > 0.05`` cannot reach ``p < 0.05``).
3. **Formal >=28,800s/slot (8h) Pure-Active-Compute & Isolation Gates**:
   - Separates ``formal_8h_abba`` blocks from ``diagnostic_only`` and
     ``disqualified`` blocks (fail-closed if any slot has ``< 28,800s`` pure
     active compute, unsplit retry backoff, mismatched ``checkpoint_sha256`` /
     ``model`` / ``reasoning_effort`` / ``budget_policy`` /
     ``frozen_judge_digest``, non-local or external pay-per-token compute, or
     mutated desktop login).
   - Preserves ``None`` / ``"unknown"`` for unavailable quota or billing fields
     without coercing them to ``0``.
4. **3D Control-Plane Overhead (<5%) & Negative-Result Preservation**:
   - Checks wall-clock, prompt-context, and tool-dispatch control-plane
     overhead ratios strictly under ``0.05``; preserves missing dimensions as
     ``None`` / ``"unverified"`` rather than faking a pass.
   - Preserves every negative and neutral block verbatim in
     ``negative_and_neutral_results``.
5. **Cross-Benchmark / Multi-Domain Diversity Audit**:
   - Checks multi-benchmark family coverage and flags single-benchmark or
     FFmpeg+Grid dominance so campaign selection cannot silently collapse onto
     one benchmark.

Domain-layer benchmark provider: owns pure statistical/audit evaluation over
public-safe JSON inputs; never mutates LoopX control-plane state or spawns
external compute.
"""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
import itertools
import json
import math
from pathlib import Path
import random
import statistics
import sys
from typing import Any

from benchmark.microbench.metrics import assert_public_safe_payload

SCHEMA_VERSION = "benchmark_abba_causal_report_v0"
FORMAL_SLOT_ACTIVE_SECONDS_MIN = 28_800.0  # 8 hours pure active compute per slot
FORMAL_BLOCK_ACTIVE_SECONDS_MIN = FORMAL_SLOT_ACTIVE_SECONDS_MIN * 4.0  # 32 hours per ABBA block
CONTROL_PLANE_OVERHEAD_MAX_RATIO = 0.05
EXACT_SIGN_FLIP_MAX_BLOCKS = 16
MONTE_CARLO_PERMUTATIONS = 20_000
BOOTSTRAP_RESAMPLES = 4_000
DEFAULT_RANDOM_SEED = 20261222
MIN_BLOCKS_FOR_TWO_SIDED_005 = 6  # exact two-sided minimum p = 2 / 2^k <= 0.05 iff k >= 6

ABBA_POSITIONS = frozenset({"A1", "B1", "B2", "A2"})
VALID_POLARITIES = frozenset({"higher_is_better", "lower_is_better"})
ALLOWED_COMPUTE_ORIGINS = frozenset({"local_fixed_subscription"})
FORBIDDEN_COMPUTE_ORIGINS = frozenset(
    {
        "external_pay_per_token_api",
        "cloud_compute",
        "remote_api",
        "external_api",
    }
)
MONOTONY_BENCHMARK_FAMILIES = frozenset({"ffmpeg", "grid", "edgebench_ffmpeg", "edgebench_grid"})
CANONICAL_SIGNAL_AXES = frozenset(
    {"uplift_discriminator", "regression_sentinel", "capability_probe"}
)
OVERHEAD_DIMENSIONS = (
    "wall_overhead_ratio",
    "context_overhead_ratio",
    "tool_overhead_ratio",
)


def _finite_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    fval = float(value)
    return fval if math.isfinite(fval) else None


def _non_negative_float(value: object) -> float | None:
    fval = _finite_float(value)
    if fval is None or fval < 0.0:
        return None
    return fval


def _non_empty_str(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    return cleaned if cleaned else None


def _signed_improvement(raw_delta: float, polarity: str) -> float:
    """Convert raw (B - A) score delta to positive-means-better improvement."""
    if polarity == "lower_is_better":
        return -raw_delta
    return raw_delta


def _normalize_overhead_dimension(slot: Mapping[str, Any], key: str) -> float | None:
    prefixed = f"control_plane_{key}"
    overhead = slot.get("control_plane_overhead")
    if isinstance(overhead, Mapping):
        if key in overhead:
            return _non_negative_float(overhead.get(key))
        if prefixed in overhead:
            return _non_negative_float(overhead.get(prefixed))
    if key in slot:
        return _non_negative_float(slot.get(key))
    if prefixed in slot:
        return _non_negative_float(slot.get(prefixed))
    if key == "wall_overhead_ratio":
        ratio = _non_negative_float(slot.get("control_plane_overhead_ratio"))
        if ratio is not None:
            return ratio
        cp_sec = _non_negative_float(slot.get("control_plane_seconds"))
        active_sec = _non_negative_float(
            slot.get("active_compute_seconds", slot.get("total_wall_seconds"))
        )
        if cp_sec is not None and active_sec is not None and active_sec > 0.0:
            return cp_sec / active_sec
    return None


def _evaluate_slot_overhead(slots: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Audit 3D control-plane overhead across all 4 slots without faking None as 0."""
    max_by_dim: dict[str, float | None] = {}
    missing_dims: list[str] = []
    exceeded_dims: list[str] = []
    for dim in OVERHEAD_DIMENSIONS:
        values = [_normalize_overhead_dimension(slot, dim) for slot in slots]
        if any(v is None for v in values):
            present = [v for v in values if v is not None]
            max_by_dim[dim] = round(max(present), 6) if present else None
            missing_dims.append(dim)
            if present and max(present) >= CONTROL_PLANE_OVERHEAD_MAX_RATIO:
                exceeded_dims.append(dim)
        else:
            dim_max = max(v for v in values if v is not None)
            max_by_dim[dim] = round(dim_max, 6)
            if dim_max >= CONTROL_PLANE_OVERHEAD_MAX_RATIO:
                exceeded_dims.append(dim)

    if exceeded_dims:
        status = "failed_over_5pct"
        under_5pct: bool | None = False
    elif missing_dims:
        status = "unverified_missing_dimensions"
        under_5pct = None
    else:
        status = "verified_under_5pct"
        under_5pct = True

    return {
        "threshold_ratio": CONTROL_PLANE_OVERHEAD_MAX_RATIO,
        "status": status,
        "all_dimensions_under_5pct": under_5pct,
        "max_ratios": max_by_dim,
        "missing_dimensions": missing_dims,
        "exceeded_dimensions": exceeded_dims,
    }


def _evaluate_billing_and_quota(slots: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Preserve unknown billing/remaining_tokens honestly across slots."""
    raw_billing = [slot.get("billing_usd", "unknown") for slot in slots]
    numeric_billing = [_non_negative_float(v) for v in raw_billing]
    if all(v is not None for v in numeric_billing) and numeric_billing:
        billing_usd: float | str = round(sum(v for v in numeric_billing if v is not None), 6)
    else:
        billing_usd = "unknown"

    remaining_tokens_vals = [slot.get("remaining_tokens") for slot in slots]
    has_only_null_remaining = all(v is None for v in remaining_tokens_vals)
    remaining_tokens: int | None
    if has_only_null_remaining:
        remaining_tokens = None
    else:
        numeric_rem = [
            int(v)
            for v in remaining_tokens_vals
            if isinstance(v, int) and not isinstance(v, bool) and v >= 0
        ]
        remaining_tokens = min(numeric_rem) if len(numeric_rem) == len(slots) else None

    return {
        "billing_usd": billing_usd,
        "remaining_tokens": remaining_tokens,
        "all_remaining_tokens_unknown": remaining_tokens is None,
    }


def evaluate_abba_block(
    block: Mapping[str, Any],
    *,
    formal_slot_active_seconds_min: float = FORMAL_SLOT_ACTIVE_SECONDS_MIN,
) -> dict[str, Any]:
    """Audit and compute drift-cancelled ABBA statistics for one [A1, B1, B2, A2] block."""
    formal_floor = _finite_float(formal_slot_active_seconds_min)
    if formal_floor is None or formal_floor < FORMAL_SLOT_ACTIVE_SECONDS_MIN:
        raise ValueError(
            "formal_slot_active_seconds_min_below_8h_floor: "
            f"{formal_slot_active_seconds_min!r} < {FORMAL_SLOT_ACTIVE_SECONDS_MIN}s; "
            "formal 8h ABBA threshold cannot be lowered below 28800s"
        )
    formal_slot_active_seconds_min = formal_floor
    block_id = _non_empty_str(block.get("block_id")) or "unknown-block"
    factor_name = _non_empty_str(block.get("factor_name")) or "unknown_factor"
    benchmark_family = (_non_empty_str(block.get("benchmark_family")) or "unknown").lower()
    case_id = _non_empty_str(block.get("case_id")) or "unknown_case"
    signal_axis = _non_empty_str(block.get("signal_axis")) or "unspecified"
    polarity = _non_empty_str(block.get("score_polarity")) or "higher_is_better"
    if polarity not in VALID_POLARITIES:
        raise ValueError(f"block {block_id}: score_polarity must be one of {sorted(VALID_POLARITIES)}")

    raw_slots = block.get("slots")
    if not isinstance(raw_slots, Sequence) or isinstance(raw_slots, (str, bytes)):
        raise ValueError(f"block {block_id}: 'slots' must be a sequence of 4 slot records")

    slot_map: dict[str, Mapping[str, Any]] = {}
    disqualification_reasons: list[str] = []
    diagnostic_reasons: list[str] = []

    if len(raw_slots) != 4:
        disqualification_reasons.append(f"expected_4_abba_slots_got_{len(raw_slots)}")

    for idx, item in enumerate(raw_slots):
        if not isinstance(item, Mapping):
            disqualification_reasons.append(f"slot_{idx}_not_mapping")
            continue
        pos = _non_empty_str(item.get("abba_position"))
        if pos not in ABBA_POSITIONS:
            disqualification_reasons.append(f"slot_{idx}_invalid_abba_position:{pos}")
            continue
        if pos in slot_map:
            disqualification_reasons.append(f"duplicate_abba_position:{pos}")
            continue
        slot_map[pos] = item

    missing_positions = sorted(ABBA_POSITIONS - set(slot_map.keys()))
    if missing_positions:
        disqualification_reasons.append(f"missing_abba_positions:{','.join(missing_positions)}")

    ordered_slots = [slot_map[p] for p in ("A1", "B1", "B2", "A2") if p in slot_map]

    # Single-factor isolation & invariant checks across all present slots.
    invariant_fields = (
        "checkpoint_sha256",
        "model",
        "reasoning_effort",
        "budget_policy",
        "frozen_judge_digest",
    )
    invariants_observed: dict[str, Any] = {}
    for field in invariant_fields:
        vals = [_non_empty_str(s.get(field)) for s in ordered_slots]
        unique_non_empty = sorted({v for v in vals if v is not None})
        if any(v is None for v in vals):
            disqualification_reasons.append(f"missing_invariant:{field}")
            invariants_observed[field] = None
        elif len(unique_non_empty) != 1:
            disqualification_reasons.append(f"mismatched_invariant:{field}")
            invariants_observed[field] = unique_non_empty
        else:
            invariants_observed[field] = unique_non_empty[0]

    # Single-factor arm isolation: A1/A2 must share baseline arm, B1/B2 must share treatment arm.
    if not missing_positions:
        a_arms = {_non_empty_str(slot_map["A1"].get("arm_id")), _non_empty_str(slot_map["A2"].get("arm_id"))}
        b_arms = {_non_empty_str(slot_map["B1"].get("arm_id")), _non_empty_str(slot_map["B2"].get("arm_id"))}
        if None in a_arms or len(a_arms) != 1:
            disqualification_reasons.append("inconsistent_baseline_arm_ids")
        if None in b_arms or len(b_arms) != 1:
            disqualification_reasons.append("inconsistent_treatment_arm_ids")
        if a_arms == b_arms and None not in a_arms:
            disqualification_reasons.append("treatment_arm_identical_to_baseline")

        # Optional explicit factor diff check across all 4 slots (fail closed if A1!=A2, B1!=B2,
        # non-mapping config, partially missing configs, >1 factor changed, or changed key != declared factor_name).
        cfg_by_pos = {pos: slot_map[pos].get("factor_config") for pos in ("A1", "B1", "B2", "A2")}
        invalid_cfg_pos = [
            pos for pos, cfg in cfg_by_pos.items() if cfg is not None and not isinstance(cfg, Mapping)
        ]
        for pos in invalid_cfg_pos:
            disqualification_reasons.append(f"invalid_factor_config_type:{pos}")
        present_cfgs = {pos: cfg for pos, cfg in cfg_by_pos.items() if isinstance(cfg, Mapping)}
        if present_cfgs and not invalid_cfg_pos:
            if len(present_cfgs) != 4:
                missing_cfgs = sorted(p for p in ("A1", "B1", "B2", "A2") if p not in present_cfgs)
                disqualification_reasons.append(
                    f"incomplete_factor_config:{','.join(missing_cfgs)}"
                )
            else:
                a1_cfg, a2_cfg = present_cfgs["A1"], present_cfgs["A2"]
                b1_cfg, b2_cfg = present_cfgs["B1"], present_cfgs["B2"]
                if dict(a1_cfg) != dict(a2_cfg):
                    disqualification_reasons.append("inconsistent_baseline_factor_config:A1!=A2")
                if dict(b1_cfg) != dict(b2_cfg):
                    disqualification_reasons.append("inconsistent_treatment_factor_config:B1!=B2")
                all_keys = set(a1_cfg.keys()) | set(b1_cfg.keys())
                changed_keys = sorted(k for k in all_keys if a1_cfg.get(k) != b1_cfg.get(k))
                if len(changed_keys) != 1:
                    disqualification_reasons.append(
                        f"single_factor_violation:changed_keys={','.join(changed_keys) or 'none'}"
                    )
                elif factor_name != "unknown_factor" and changed_keys[0] != factor_name:
                    disqualification_reasons.append(
                        f"changed_key_mismatch:expected={factor_name}:observed={changed_keys[0]}"
                    )

    # Local fixed subscription & desktop-unchanged enforcement.
    for pos, slot in slot_map.items():
        origin = (_non_empty_str(slot.get("compute_origin")) or "").lower()
        if origin in FORBIDDEN_COMPUTE_ORIGINS:
            disqualification_reasons.append(f"forbidden_compute_origin:{pos}:{origin}")
        elif origin not in ALLOWED_COMPUTE_ORIGINS:
            disqualification_reasons.append(f"unverified_compute_origin:{pos}:{origin or 'missing'}")

        if slot.get("desktop_unchanged") is not True:
            disqualification_reasons.append(f"desktop_unchanged_not_true:{pos}")

        raw_unsplit = slot.get("unsplit_retry_backoff")
        if raw_unsplit is True:
            disqualification_reasons.append(f"unsplit_retry_backoff_detected:{pos}")
        elif raw_unsplit is not None and not isinstance(raw_unsplit, bool):
            disqualification_reasons.append(f"invalid_unsplit_retry_backoff_type:{pos}")

        if slot.get("evidence_tier") == "deterministic_smoke" or slot.get("driver_kind") == "deterministic_smoke":
            diagnostic_reasons.append(f"deterministic_smoke_driver:{pos}")

    # Pure active compute check (>=28,800s per slot, excluding wait/pause/retry/judge).
    slot_active_seconds: dict[str, float | None] = {}
    slot_excluded_seconds: dict[str, float | None] = {}
    for pos in ("A1", "B1", "B2", "A2"):
        if pos not in slot_map:
            slot_active_seconds[pos] = None
            slot_excluded_seconds[pos] = None
            continue
        slot = slot_map[pos]
        active = _non_negative_float(slot.get("active_compute_seconds"))
        slot_active_seconds[pos] = round(active, 3) if active is not None else None
        excluded = 0.0
        has_excluded_field = False
        for ex_key in (
            "quota_wait_seconds",
            "pause_seconds",
            "retry_backoff_seconds",
            "judge_scoring_seconds",
            "excluded_non_active_seconds",
        ):
            ex_val = _non_negative_float(slot.get(ex_key))
            if ex_val is not None:
                excluded += ex_val
                has_excluded_field = True
        slot_excluded_seconds[pos] = round(excluded, 3) if has_excluded_field else None

        if active is None:
            disqualification_reasons.append(f"missing_active_compute_seconds:{pos}")
        elif active < formal_slot_active_seconds_min:
            diagnostic_reasons.append(
                f"active_compute_below_8h_floor:{pos}:{round(active, 1)}s<{round(formal_slot_active_seconds_min, 1)}s"
            )

        wall = _non_negative_float(slot.get("total_wall_seconds"))
        if active is not None and wall is not None and active > wall + 1e-6:
            disqualification_reasons.append(f"active_exceeds_wall_seconds:{pos}")

    # 3D control-plane overhead check.
    overhead = _evaluate_slot_overhead(ordered_slots)
    if overhead["all_dimensions_under_5pct"] is False:
        disqualification_reasons.append(
            f"control_plane_overhead_ge_5pct:{','.join(overhead['exceeded_dimensions'])}"
        )

    # ABBA statistical decomposition.
    scores: dict[str, float | None] = {}
    for pos in ("A1", "B1", "B2", "A2"):
        scores[pos] = _finite_float(slot_map[pos].get("score")) if pos in slot_map else None

    if any(scores[p] is None for p in ("A1", "B1", "B2", "A2")):
        disqualification_reasons.append("missing_or_nonfinite_slot_score")
        stats_block: dict[str, Any] = {
            "scores": scores,
            "score_polarity": polarity,
            "mean_a": None,
            "mean_b": None,
            "raw_treatment_delta": None,
            "signed_improvement": None,
            "linear_drift_a": None,
            "linear_drift_b": None,
            "carryover_asymmetry": None,
            "within_arm_spread": None,
            "signal_to_noise": None,
            "direction": "invalid",
        }
    else:
        a1 = float(scores["A1"])  # type: ignore[arg-type]
        b1 = float(scores["B1"])  # type: ignore[arg-type]
        b2 = float(scores["B2"])  # type: ignore[arg-type]
        a2 = float(scores["A2"])  # type: ignore[arg-type]
        mean_a = (a1 + a2) / 2.0
        mean_b = (b1 + b2) / 2.0
        raw_delta = mean_b - mean_a
        signed_imp = _signed_improvement(raw_delta, polarity)
        drift_a = a2 - a1
        drift_b = b2 - b1
        # In [A1, B1, B2, A2], under purely linear drift t -> c*t at times (0,1,2,3):
        # (B1 - A1) = delta + c, (B2 - A2) = delta - c -> difference = 2c.
        # Half-difference minus average linear drift ((drift_a / 3) + drift_b) / 2
        # isolates non-linear carryover/session contamination; we also expose raw
        # pair asymmetry (B1 - A1) - (B2 - A2) directly.
        carryover_asymmetry = (b1 - a1) - (b2 - a2)
        within_arm_spread = max(abs(drift_a), abs(drift_b))
        snr = (abs(raw_delta) / within_arm_spread) if within_arm_spread > 0.0 else None

        if abs(signed_imp) <= 1e-12:
            direction = "neutral"
        elif signed_imp > 0.0:
            direction = "positive"
        else:
            direction = "negative"

        stats_block = {
            "scores": {k: round(float(v), 6) for k, v in scores.items() if v is not None},
            "score_polarity": polarity,
            "mean_a": round(mean_a, 6),
            "mean_b": round(mean_b, 6),
            "raw_treatment_delta": round(raw_delta, 6),
            "signed_improvement": round(signed_imp, 6),
            "linear_drift_a": round(drift_a, 6),
            "linear_drift_b": round(drift_b, 6),
            "carryover_asymmetry": round(carryover_asymmetry, 6),
            "within_arm_spread": round(within_arm_spread, 6),
            "signal_to_noise": round(snr, 6) if snr is not None else None,
            "direction": direction,
        }

    # Final qualification tier (strict fail-closed hierarchy).
    if disqualification_reasons:
        qualification = "disqualified"
    elif diagnostic_reasons or overhead["all_dimensions_under_5pct"] is None:
        if overhead["all_dimensions_under_5pct"] is None:
            diagnostic_reasons.append(
                f"unverified_overhead_dimensions:{','.join(overhead['missing_dimensions'])}"
            )
        qualification = "diagnostic_only"
    else:
        qualification = "formal_8h_abba"

    total_active = (
        round(sum(v for v in slot_active_seconds.values() if v is not None), 3)
        if all(v is not None for v in slot_active_seconds.values())
        else None
    )

    return {
        "block_id": block_id,
        "factor_name": factor_name,
        "benchmark_family": benchmark_family,
        "case_id": case_id,
        "signal_axis": signal_axis,
        "qualification": qualification,
        "formal_eligible": qualification == "formal_8h_abba",
        "disqualification_reasons": disqualification_reasons,
        "diagnostic_reasons": diagnostic_reasons,
        "invariants": invariants_observed,
        "active_compute_seconds_by_slot": slot_active_seconds,
        "excluded_non_active_seconds_by_slot": slot_excluded_seconds,
        "total_block_active_compute_seconds": total_active,
        "overhead_3d": overhead,
        "billing_and_quota": _evaluate_billing_and_quota(ordered_slots),
        "statistics": stats_block,
    }


def _validate_finite_deltas(deltas: Sequence[float]) -> list[float]:
    cleaned: list[float] = []
    for idx, val in enumerate(deltas):
        fval = _finite_float(val)
        if fval is None:
            raise ValueError(f"deltas[{idx}] must be a finite number (got {val!r})")
        cleaned.append(fval)
    return cleaned


def paired_sign_flip_p_value(
    deltas: Sequence[float],
    *,
    seed: int = DEFAULT_RANDOM_SEED,
    monte_carlo_draws: int = MONTE_CARLO_PERMUTATIONS,
) -> dict[str, Any]:
    """Compute two-sided paired sign-flip randomization p-value over block deltas."""
    clean_deltas = _validate_finite_deltas(deltas)
    n = len(clean_deltas)
    if n == 0:
        return {
            "block_count": 0,
            "method": "none",
            "p_value_two_sided": None,
            "min_achievable_p_value": None,
            "can_reach_alpha_005": False,
            "status": "no_formal_blocks",
        }

    observed_abs_mean = abs(statistics.fmean(clean_deltas))
    min_achievable = 2.0 / (2**n) if n <= 50 else 0.0
    can_reach_005 = n >= MIN_BLOCKS_FOR_TWO_SIDED_005

    if n <= EXACT_SIGN_FLIP_MAX_BLOCKS:
        total = 1 << n
        extreme = 0
        for signs in itertools.product((-1.0, 1.0), repeat=n):
            mean_val = sum(s * d for s, d in zip(signs, clean_deltas, strict=True)) / n
            if abs(mean_val) >= observed_abs_mean - 1e-12:
                extreme += 1
        p_val = extreme / total
        method = "exact_sign_flip"
    else:
        rng = random.Random(seed)
        extreme = 0
        for _ in range(monte_carlo_draws):
            mean_val = sum((d if rng.getrandbits(1) else -d) for d in clean_deltas) / n
            if abs(mean_val) >= observed_abs_mean - 1e-12:
                extreme += 1
        # Phipson-Smyth +1 correction for Monte Carlo p-values.
        p_val = (extreme + 1) / (monte_carlo_draws + 1)
        method = "monte_carlo_sign_flip"

    if not can_reach_005:
        status = "insufficient_n_for_significance"
    elif p_val < 0.05:
        status = "statistically_significant_alpha_005"
    else:
        status = "not_significant_alpha_005"

    return {
        "block_count": n,
        "method": method,
        "p_value_two_sided": round(p_val, 6),
        "min_achievable_p_value": round(min_achievable, 6),
        "can_reach_alpha_005": can_reach_005,
        "status": status,
    }


def deterministic_bootstrap_ci(
    deltas: Sequence[float],
    *,
    seed: int = DEFAULT_RANDOM_SEED,
    resamples: int = BOOTSTRAP_RESAMPLES,
) -> dict[str, Any]:
    """Compute deterministic percentile bootstrap 95% CI for mean improvement."""
    clean_deltas = _validate_finite_deltas(deltas)
    n = len(clean_deltas)
    if n == 0:
        return {"mean": None, "ci95_low": None, "ci95_high": None, "resamples": 0}
    if n == 1:
        val = round(clean_deltas[0], 6)
        return {"mean": val, "ci95_low": val, "ci95_high": val, "resamples": 0}

    rng = random.Random(seed)
    means: list[float] = []
    for _ in range(resamples):
        sample = [clean_deltas[rng.randrange(n)] for _ in range(n)]
        means.append(statistics.fmean(sample))
    means.sort()
    lo_idx = max(0, int(math.floor(0.025 * (resamples - 1))))
    hi_idx = min(resamples - 1, int(math.ceil(0.975 * (resamples - 1))))
    return {
        "mean": round(statistics.fmean(clean_deltas), 6),
        "ci95_low": round(means[lo_idx], 6),
        "ci95_high": round(means[hi_idx], 6),
        "resamples": resamples,
    }


def audit_campaign_diversity(blocks: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Audit cross-benchmark family diversity and anti-monotony guardrails."""
    formal_blocks = [b for b in blocks if b.get("formal_eligible") is True]
    scope_blocks = formal_blocks if formal_blocks else list(blocks)
    scope_kind = "formal_8h_abba_blocks" if formal_blocks else "all_submitted_blocks_no_formal_yet"

    family_counts = Counter(str(b.get("benchmark_family", "unknown")) for b in scope_blocks)
    axis_counts = Counter(str(b.get("signal_axis", "unspecified")) for b in scope_blocks)
    total = len(scope_blocks)

    dominant_family: str | None = None
    dominant_share: float | None = None
    dom_cnt = 0
    if total > 0:
        dominant_family, dom_cnt = family_counts.most_common(1)[0]
        dominant_share = round(dom_cnt / total, 4)

    monotony_count = sum(
        cnt for fam, cnt in family_counts.items() if fam.lower() in MONOTONY_BENCHMARK_FAMILIES
    )
    monotony_share = round(monotony_count / total, 4) if total > 0 else None

    warnings: list[str] = []
    if len(family_counts) < 2:
        warnings.append("single_benchmark_family_only")
    if total >= 2 and dom_cnt * 5 > total * 3:
        warnings.append(f"single_benchmark_dominance:{dominant_family}:{dominant_share:.2f}")
    if total > 0 and monotony_count * 4 > total * 3:
        warnings.append(f"ffmpeg_grid_monotony_share:{monotony_share:.2f}")

    missing_signal_axes = sorted(CANONICAL_SIGNAL_AXES - set(axis_counts.keys()))
    if missing_signal_axes:
        warnings.append(f"uncovered_signal_axes:{','.join(missing_signal_axes)}")

    return {
        "evaluated_scope": scope_kind,
        "block_count": total,
        "distinct_benchmark_families": sorted(family_counts.keys()),
        "benchmark_family_counts": dict(sorted(family_counts.items())),
        "dominant_benchmark_family": dominant_family,
        "dominant_benchmark_share": dominant_share,
        "ffmpeg_grid_combined_share": monotony_share,
        "signal_axis_counts": dict(sorted(axis_counts.items())),
        "missing_canonical_signal_axes": missing_signal_axes,
        "diversity_balanced": len(warnings) == 0 and total >= 2,
        "warnings": warnings,
    }


def _resolve_summary_polarity(summary: Mapping[str, Any]) -> str:
    """Resolve score polarity from score_polarity, PR #12102 metric_direction/higher_is_better, or PR #12155 metadata."""
    for candidate in (summary.get("score_polarity"), summary.get("metric_direction")):
        val = _non_empty_str(candidate)
        if val in VALID_POLARITIES:
            return val
    hib = summary.get("higher_is_better")
    if isinstance(hib, bool):
        return "higher_is_better" if hib else "lower_is_better"
    ckpt = summary.get("checkpoint_info")
    if isinstance(ckpt, Mapping):
        for nested in (ckpt, ckpt.get("paired_eligibility")):
            if isinstance(nested, Mapping):
                val = _non_empty_str(nested.get("score_polarity"))
                if val in VALID_POLARITIES:
                    return val
    return "higher_is_better"


def adapt_ckpt_ablation_summary(
    summary: Mapping[str, Any],
    *,
    factor_name: str,
    benchmark_family: str,
    case_id: str,
    signal_axis: str = "uplift_discriminator",
    score_polarity: str | None = None,
) -> list[dict[str, Any]]:
    """Convert raw ckpt_ablation.py output into canonical ABBA block records."""
    resolved_polarity = (
        score_polarity if score_polarity is not None else _resolve_summary_polarity(summary)
    )
    slot_results = summary.get("slot_results")
    if not isinstance(slot_results, Sequence) or isinstance(slot_results, (str, bytes)):
        raise ValueError("ckpt_ablation summary must contain a 'slot_results' sequence")

    ckpt_raw = summary.get("checkpoint_info")
    ckpt: Mapping[str, Any] = ckpt_raw if isinstance(ckpt_raw, Mapping) else {}
    plan_raw = summary.get("plan")
    plan: Mapping[str, Any] = plan_raw if isinstance(plan_raw, Mapping) else {}

    by_pair: dict[str, list[dict[str, Any]]] = {}
    for row in slot_results:
        if not isinstance(row, Mapping):
            continue
        pair_id = _non_empty_str(row.get("pair_id")) or "pair-0"
        slot_record: dict[str, Any] = {
            "abba_position": row.get("abba_position"),
            "arm_id": row.get("arm_id"),
            "score": row.get("peak_score", row.get("score")),
            "checkpoint_sha256": row.get("checkpoint_sha256", ckpt.get("checkpoint_sha256")),
            "model": row.get("model", plan.get("model")),
            "reasoning_effort": row.get("reasoning_effort", plan.get("reasoning_effort")),
            "budget_policy": row.get("budget_policy", plan.get("budget_policy")),
            "frozen_judge_digest": row.get("frozen_judge_digest", ckpt.get("frozen_judge_digest")),
            "compute_origin": row.get("compute_origin", plan.get("compute_origin")),
            "desktop_unchanged": row.get("desktop_unchanged", plan.get("desktop_unchanged")),
            "active_compute_seconds": row.get("active_compute_seconds"),
            "total_wall_seconds": row.get("total_wall_seconds"),
            "control_plane_seconds": row.get("control_plane_seconds"),
            "control_plane_overhead": row.get("control_plane_overhead"),
            "billing_usd": row.get("billing_usd", "unknown"),
            "remaining_tokens": row.get("remaining_tokens"),
            "evidence_tier": row.get("evidence_tier", summary.get("evidence_tier")),
            "driver_kind": row.get("driver_kind", summary.get("driver_kind")),
            "unsplit_retry_backoff": row.get("unsplit_retry_backoff", False),
        }
        by_pair.setdefault(pair_id, []).append(slot_record)

    blocks: list[dict[str, Any]] = []
    for pair_id, slots in sorted(by_pair.items()):
        blocks.append(
            {
                "block_id": pair_id,
                "factor_name": factor_name,
                "benchmark_family": benchmark_family,
                "case_id": case_id,
                "signal_axis": signal_axis,
                "score_polarity": resolved_polarity,
                "slots": slots,
            }
        )
    return blocks


def evaluate_abba_campaign(
    blocks: Iterable[Mapping[str, Any]],
    *,
    campaign_id: str = "abba-campaign",
    formal_slot_active_seconds_min: float = FORMAL_SLOT_ACTIVE_SECONDS_MIN,
    seed: int = DEFAULT_RANDOM_SEED,
) -> dict[str, Any]:
    """Evaluate a multi-factor, multi-benchmark ABBA campaign end to end."""
    formal_floor = _finite_float(formal_slot_active_seconds_min)
    if formal_floor is None or formal_floor < FORMAL_SLOT_ACTIVE_SECONDS_MIN:
        raise ValueError(
            "formal_slot_active_seconds_min_below_8h_floor: "
            f"{formal_slot_active_seconds_min!r} < {FORMAL_SLOT_ACTIVE_SECONDS_MIN}s; "
            "formal 8h ABBA threshold cannot be lowered below 28800s"
        )
    formal_slot_active_seconds_min = formal_floor
    evaluated_blocks = [
        evaluate_abba_block(block, formal_slot_active_seconds_min=formal_slot_active_seconds_min)
        for block in blocks
    ]

    seen_block_ids: set[str] = set()
    duplicate_block_ids: set[str] = set()
    for eb in evaluated_blocks:
        bid = str(eb["block_id"]).strip()
        if bid in seen_block_ids:
            duplicate_block_ids.add(bid)
        else:
            seen_block_ids.add(bid)
    if duplicate_block_ids:
        raise ValueError(
            "duplicate_block_id: campaign contains duplicate block_id values: "
            + ", ".join(sorted(duplicate_block_ids))
        )

    by_factor: dict[str, list[dict[str, Any]]] = {}
    for eb in evaluated_blocks:
        by_factor.setdefault(eb["factor_name"], []).append(eb)

    factor_summaries: dict[str, dict[str, Any]] = {}
    for factor_name, f_blocks in sorted(by_factor.items()):
        formal = [b for b in f_blocks if b["qualification"] == "formal_8h_abba"]
        diagnostic = [b for b in f_blocks if b["qualification"] == "diagnostic_only"]
        disqualified = [b for b in f_blocks if b["qualification"] == "disqualified"]

        formal_deltas = [
            float(b["statistics"]["signed_improvement"])
            for b in formal
            if b["statistics"]["signed_improvement"] is not None
        ]
        all_valid_deltas = [
            float(b["statistics"]["signed_improvement"])
            for b in f_blocks
            if b["qualification"] != "disqualified"
            and b["statistics"]["signed_improvement"] is not None
        ]

        inference = paired_sign_flip_p_value(formal_deltas, seed=seed)
        ci = deterministic_bootstrap_ci(formal_deltas, seed=seed)

        pos_count = sum(1 for d in formal_deltas if d > 1e-12)
        neg_count = sum(1 for d in formal_deltas if d < -1e-12)
        neu_count = len(formal_deltas) - pos_count - neg_count

        total_formal_active = round(
            sum(
                float(b["total_block_active_compute_seconds"])
                for b in formal
                if b["total_block_active_compute_seconds"] is not None
            ),
            3,
        )

        factor_summaries[factor_name] = {
            "factor_name": factor_name,
            "total_blocks": len(f_blocks),
            "formal_8h_blocks": len(formal),
            "diagnostic_only_blocks": len(diagnostic),
            "disqualified_blocks": len(disqualified),
            "total_formal_active_compute_seconds": total_formal_active,
            "formal_direction_counts": {
                "positive": pos_count,
                "negative": neg_count,
                "neutral": neu_count,
            },
            "formal_mean_signed_improvement": ci["mean"],
            "formal_ci95_low": ci["ci95_low"],
            "formal_ci95_high": ci["ci95_high"],
            "formal_randomization_test": inference,
            "diagnostic_inclusive_mean_signed_improvement": (
                round(statistics.fmean(all_valid_deltas), 6) if all_valid_deltas else None
            ),
            "benchmarks_covered": sorted({b["benchmark_family"] for b in formal}),
        }

    negative_and_neutral = [
        {
            "block_id": b["block_id"],
            "factor_name": b["factor_name"],
            "benchmark_family": b["benchmark_family"],
            "case_id": b["case_id"],
            "qualification": b["qualification"],
            "direction": b["statistics"]["direction"],
            "signed_improvement": b["statistics"]["signed_improvement"],
            "carryover_asymmetry": b["statistics"]["carryover_asymmetry"],
        }
        for b in evaluated_blocks
        if b["statistics"]["direction"] in {"negative", "neutral"}
    ]

    qual_counts = Counter(b["qualification"] for b in evaluated_blocks)
    diversity = audit_campaign_diversity(evaluated_blocks)

    payload: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "campaign_id": campaign_id,
        "policy": {
            "formal_slot_active_seconds_min": formal_slot_active_seconds_min,
            "formal_block_active_seconds_min": formal_slot_active_seconds_min * 4.0,
            "control_plane_overhead_max_ratio": CONTROL_PLANE_OVERHEAD_MAX_RATIO,
            "min_blocks_for_two_sided_alpha_005": MIN_BLOCKS_FOR_TWO_SIDED_005,
            "allowed_compute_origins": sorted(ALLOWED_COMPUTE_ORIGINS),
        },
        "overview": {
            "total_blocks": len(evaluated_blocks),
            "formal_8h_blocks": qual_counts.get("formal_8h_abba", 0),
            "diagnostic_only_blocks": qual_counts.get("diagnostic_only", 0),
            "disqualified_blocks": qual_counts.get("disqualified", 0),
            "formal_claim_eligible": (
                qual_counts.get("formal_8h_abba", 0) > 0
                and qual_counts.get("disqualified", 0) == 0
            ),
        },
        "factor_summaries": factor_summaries,
        "diversity_audit": diversity,
        "negative_and_neutral_results": negative_and_neutral,
        "blocks": evaluated_blocks,
    }
    assert_public_safe_payload(payload, label="abba_causal_report")
    return payload


def render_abba_report_markdown(report: Mapping[str, Any]) -> str:
    """Render concise public-safe Markdown report preserving negative and unknown fields."""
    ov = report["overview"]
    div = report["diversity_audit"]
    lines = [
        f"## ABBA Causal Statistics Report (`{report['campaign_id']}`)",
        "",
        f"- **Blocks:** total=`{ov['total_blocks']}`, formal_8h=`{ov['formal_8h_blocks']}`, "
        f"diagnostic_only=`{ov['diagnostic_only_blocks']}`, disqualified=`{ov['disqualified_blocks']}`",
        f"- **Diversity (`{div['evaluated_scope']}`):** balanced=`{div['diversity_balanced']}`, "
        f"families=`{', '.join(div['distinct_benchmark_families']) or 'none'}`, "
        f"warnings=`{', '.join(div['warnings']) or 'none'}`",
        "",
        "| Factor | Formal 8h | Diagnostic | Disqualified | Mean Δ (+better) | 95% CI | p (2-sided) | Status | Pos/Neg/Neu |",
        "|---|---:|---:|---:|---:|---|---:|---|---|",
    ]
    for factor, row in sorted(report["factor_summaries"].items()):
        rt = row["formal_randomization_test"]
        dc = row["formal_direction_counts"]
        ci_str = (
            f"[{row['formal_ci95_low']}, {row['formal_ci95_high']}]"
            if row["formal_ci95_low"] is not None
            else "n/a"
        )
        lines.append(
            f"| `{factor}` | `{row['formal_8h_blocks']}` | `{row['diagnostic_only_blocks']}` | "
            f"`{row['disqualified_blocks']}` | `{row['formal_mean_signed_improvement']}` | "
            f"`{ci_str}` | `{rt['p_value_two_sided']}` | `{rt['status']}` | "
            f"`{dc['positive']}/{dc['negative']}/{dc['neutral']}` |"
        )
    neg = report.get("negative_and_neutral_results", [])
    if neg:
        lines.extend(["", "### Preserved Negative & Neutral Blocks", ""])
        for item in neg:
            lines.append(
                f"- `{item['block_id']}` (`{item['factor_name']}` / `{item['benchmark_family']}` / "
                f"`{item['qualification']}`): direction=`{item['direction']}`, "
                f"signed_improvement=`{item['signed_improvement']}`, "
                f"carryover_asymmetry=`{item['carryover_asymmetry']}`"
            )
    return "\n".join(lines)


def _adapt_study_manifest_groups(data: Mapping[str, Any]) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    for group in data.get("groups", []):
        if not isinstance(group, Mapping):
            continue
        raw_slots = group.get("slots")
        if not isinstance(raw_slots, list) or len(raw_slots) != 4:
            continue
        if any(not isinstance(s, Mapping) or s.get("status") != "completed" for s in raw_slots):
            continue
        min_sec = _non_negative_float(group.get("min_active_compute_seconds")) or FORMAL_SLOT_ACTIVE_SECONDS_MIN
        budget_policy = f"pure_active_ge_{int(round(min_sec))}s"
        factor = _non_empty_str(group.get("factor")) or "unspecified_factor"
        blocks.append(
            {
                "block_id": _non_empty_str(group.get("group_id")) or "unknown-group",
                "factor_name": factor,
                "benchmark_family": _non_empty_str(group.get("benchmark_family")) or "checkpoint_abba",
                "case_id": _non_empty_str(group.get("task_id")) or "unknown_case",
                "signal_axis": _non_empty_str(group.get("stage")) or "unspecified",
                "score_polarity": _non_empty_str(group.get("score_polarity")) or "higher_is_better",
                "slots": [
                    {
                        "abba_position": s.get("position"),
                        "arm_id": f"{factor}:{group.get('baseline_value') if s.get('arm') == 'baseline' else group.get('treatment_value')}",
                        "factor_config": s.get("factor_settings"),
                        "checkpoint_sha256": group.get("checkpoint_sha256"),
                        "model": group.get("model_id"),
                        "reasoning_effort": group.get("reasoning_effort"),
                        "budget_policy": budget_policy,
                        "frozen_judge_digest": s.get("observed_frozen_judge_digest", group.get("frozen_judge_digest")),
                        "compute_origin": "local_fixed_subscription",
                        "desktop_unchanged": True,
                        "active_compute_seconds": s.get("active_compute_seconds"),
                        "excluded_non_active_seconds": s.get("excluded_non_active_seconds"),
                        "score": s.get("score"),
                        "control_plane_wall_overhead_ratio": s.get("control_plane_wall_overhead_ratio"),
                        "control_plane_context_overhead_ratio": s.get("control_plane_context_overhead_ratio"),
                        "control_plane_tool_overhead_ratio": s.get("control_plane_tool_overhead_ratio"),
                        "billing_usd": s.get("billing_usd", "unknown"),
                    }
                    for s in raw_slots
                ],
            }
        )
    return blocks


def _load_blocks_from_json(path: Path) -> tuple[str, list[dict[str, Any]]]:
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, Mapping) and "blocks" in data and isinstance(data["blocks"], list):
        campaign_id = _non_empty_str(data.get("campaign_id")) or path.stem
        return campaign_id, data["blocks"]
    if (
        isinstance(data, Mapping)
        and data.get("schema_version") == "benchmark_abba_study_manifest_v0"
        and isinstance(data.get("groups"), list)
    ):
        campaign_id = _non_empty_str(data.get("study_id")) or path.stem
        return campaign_id, _adapt_study_manifest_groups(data)
    if isinstance(data, Mapping) and "slot_results" in data:
        campaign_id = _non_empty_str(data.get("campaign_id")) or path.stem
        blocks = adapt_ckpt_ablation_summary(
            data,
            factor_name=_non_empty_str(data.get("factor_name")) or "unspecified_factor",
            benchmark_family=_non_empty_str(data.get("benchmark_family")) or "unknown",
            case_id=_non_empty_str(data.get("case_id")) or path.stem,
            signal_axis=_non_empty_str(data.get("signal_axis")) or "uplift_discriminator",
            score_polarity=_resolve_summary_polarity(data),
        )
        return campaign_id, blocks
    if isinstance(data, list):
        return path.stem, data
    raise ValueError(
        "Input JSON must contain 'blocks', 'slot_results', benchmark_abba_study_manifest_v0 'groups', or a top-level list of blocks"
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Evaluate single-factor 8h/slot checkpoint ABBA campaigns with drift & diversity audits."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    ev = sub.add_parser("evaluate", help="Evaluate one or more ABBA campaign JSON files.")
    ev.add_argument("--input", type=Path, required=True, help="Path to ABBA campaign JSON input.")
    ev.add_argument("--campaign-id", default=None, help="Optional override campaign identifier.")
    ev.add_argument(
        "--formal-slot-min-seconds",
        type=float,
        default=FORMAL_SLOT_ACTIVE_SECONDS_MIN,
        help="Minimum pure active compute seconds per slot (default: 28800 = 8h).",
    )
    ev.add_argument("--seed", type=int, default=DEFAULT_RANDOM_SEED)
    ev.add_argument("--format", choices=("json", "markdown"), default="json")
    ev.add_argument("--output-json", type=Path, default=None)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "evaluate":
        inferred_id, blocks = _load_blocks_from_json(args.input)
        report = evaluate_abba_campaign(
            blocks,
            campaign_id=args.campaign_id or inferred_id,
            formal_slot_active_seconds_min=args.formal_slot_min_seconds,
            seed=args.seed,
        )
        if args.output_json is not None:
            args.output_json.parent.mkdir(parents=True, exist_ok=True)
            args.output_json.write_text(
                json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
            )
        if args.format == "markdown":
            print(render_abba_report_markdown(report))
        else:
            print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
