"""Unified fail-closed preflight gate for 4-factor 8h/slot checkpoint ABBA launches.

Validates every operational, scientific, and quota precondition before a
32-hour single-factor ABBA block (Auto Fold, Stride, Session Retrieval, or
Turn Memory) spends local authorized fixed-subscription quota:

1. **Checkpoint Qualification & Non-Saturation Gate**:
   - Verifies 64-hex ``checkpoint_sha256``, ``entity_archive_verified=True``,
     ``double_restore_score_match=True``, ``paired_eligible=True`` (rejecting
     already-saturated baselines such as 50/50 Grid), and 64-hex
     ``frozen_judge_digest`` for formal runs.
2. **Single-Factor Isolation Gate**:
   - Confirms identical ``checkpoint_sha256``, ``model``, ``reasoning_effort``,
     and ``budget_policy`` across arms A and B, with exactly one changed key in
     ``factor_config`` matching the declared canonical factor.
3. **Factor-Specific Production Readiness Gate**:
   - ``auto_fold``: verifies resume prompt context watermark meets or exceeds
     the fold activation threshold AND verifies ``resume_tool_schema_sha256``
     matches the checkpoint's sealed ``tool_schema_sha256`` (preventing silent
     tool-schema pruning drops before activation).
   - ``stride``: verifies distinct positive integer stride targets within cap.
   - ``session_retrieval``: verifies non-empty frozen rollout history and caps
     bounded by canonical M4 Workbench limits (``M4_MAX_HIT_CHARS``,
     ``M4_MAX_SEARCH_TOTAL_CHARS``, ``M4_MAX_READ_SLICE_CHARS``).
   - ``turn_memory``: verifies clone-private memory isolation and distinct
     baseline/treatment memory scopes (no cross-arm leakage).
4. **Pure Active-Compute Floor Gate**:
   - Formal runs require ``slot_active_compute_seconds >= 28,800s`` (8h/slot,
     32h/block) excluding quota wait, pause, retry backoff, and judge scoring;
     diagnostic smokes are explicitly stamped ``formal_claim_eligible=False``.
5. **Local Fixed-Subscription Pool & Headroom Gate**:
   - Strictly forbids external pay-per-token APIs, cloud compute, and mutated
     desktop logins (``desktop_unchanged=True`` required).
   - Filters sanitized ``NativeHost.observe()``-shaped slot observations to
     eligible ``pro`` slots (never selecting ``free`` tier or exhausted/
     unavailable slots), selects the ``pro`` slot with the highest verifiable
     remaining percentage, fails closed when below ``min_pro_remaining_pct``,
     and surfaces the earliest ``reset_at`` epoch while preserving
     ``billing_usd="unknown"`` and ``remaining_tokens=None``.

Domain-layer read-only preflight provider: never mutates LoopX state, never
switches desktop logins, and never launches live compute
(``execution_authority_granted=False``, ``launches_runs=False``).
"""

from __future__ import annotations

import argparse
from collections.abc import Mapping, Sequence
import json
import math
from pathlib import Path
import re
import sys
from typing import Any

from benchmark.microbench.m4_session_retrieval import (
    M4_MAX_HIT_CHARS,
    M4_MAX_READ_SLICE_CHARS,
    M4_MAX_SEARCH_TOTAL_CHARS,
)
from benchmark.microbench.metrics import assert_public_safe_payload

SCHEMA_VERSION = "benchmark_abba_preflight_receipt_v0"
FORMAL_SLOT_ACTIVE_SECONDS_MIN = 28_800.0
DEFAULT_FORMAL_MIN_PRO_REMAINING_PCT = 40.0
DEFAULT_DIAGNOSTIC_MIN_PRO_REMAINING_PCT = 5.0
DEFAULT_MAX_STRIDE_TURNS = 32

CANONICAL_ABBA_FACTORS = frozenset({"auto_fold", "stride", "session_retrieval", "turn_memory"})
VALID_MODES = frozenset({"formal_8h", "diagnostic_smoke"})
ALLOWED_COMPUTE_ORIGINS = frozenset({"local_fixed_subscription"})
FORBIDDEN_COMPUTE_ORIGINS = frozenset(
    {"external_pay_per_token_api", "cloud_compute", "remote_api", "external_api"}
)
_HEX64_RE = re.compile(r"^[0-9a-f]{64}$")


def _non_empty_str(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    return cleaned if cleaned else None


def _finite_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    fval = float(value)
    return fval if math.isfinite(fval) else None


def _positive_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return None
    return value


def _is_hex64(value: object) -> bool:
    return isinstance(value, str) and bool(_HEX64_RE.fullmatch(value))


def _as_mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def select_best_local_pro_slot(
    pool_observations: Sequence[Mapping[str, Any]],
    *,
    min_remaining_pct: float = DEFAULT_FORMAL_MIN_PRO_REMAINING_PCT,
) -> dict[str, Any]:
    """Select the authorized local Pro slot with the highest verifiable remaining headroom.

    Ignores free-tier, unavailable, or limit-reached slots. Never inspects or
    serializes credentials, emails, account IDs, or local file paths.
    """
    min_pct = _finite_float(min_remaining_pct)
    if min_pct is None or min_pct < 0.0 or min_pct > 100.0:
        raise ValueError("min_remaining_pct must be a finite number in [0, 100]")
    candidates: list[tuple[float, dict[str, Any]]] = []
    inspected: list[dict[str, Any]] = []
    pro_reset_epochs: list[int] = []

    for row in pool_observations:
        if not isinstance(row, Mapping):
            continue
        raw_slot = _non_empty_str(row.get("slot"))
        slot_valid = raw_slot is not None
        slot_id = raw_slot or "unknown"
        status = (_non_empty_str(row.get("status")) or "unknown").lower()
        usage = _as_mapping(row.get("usage"))
        plan_type = (_non_empty_str(usage.get("plan_type")) or _non_empty_str(row.get("plan_type")) or "unknown").lower()
        rate_limit = _as_mapping(usage.get("rate_limit"))
        primary = _as_mapping(rate_limit.get("primary_window"))

        used_pct = _finite_float(primary.get("used_percent"))
        valid_used_pct = used_pct is not None and 0.0 <= used_pct <= 100.0
        raw_remaining_pct = (100.0 - used_pct) if valid_used_pct else None
        remaining_pct = round(raw_remaining_pct, 2) if raw_remaining_pct is not None else None
        reset_at_raw = primary.get("reset_at")
        reset_at = (
            int(reset_at_raw)
            if isinstance(reset_at_raw, int) and not isinstance(reset_at_raw, bool) and reset_at_raw > 0
            else None
        )
        allowed = rate_limit.get("allowed")
        limit_reached = rate_limit.get("limit_reached")

        if slot_valid and plan_type == "pro" and reset_at is not None:
            pro_reset_epochs.append(reset_at)

        eligible = (
            slot_valid
            and status == "ok"
            and plan_type == "pro"
            and allowed is True
            and limit_reached is False
            and raw_remaining_pct is not None
        )
        entry = {
            "slot": slot_id,
            "status": status,
            "plan_type": plan_type,
            "remaining_pct": remaining_pct,
            "reset_at": reset_at,
            "eligible_pro": eligible,
        }
        inspected.append(entry)
        if eligible and raw_remaining_pct is not None:
            candidates.append((raw_remaining_pct, entry))

    candidates.sort(key=lambda item: (-item[0], str(item[1]["slot"])))
    best_raw_remaining, best = candidates[0] if candidates else (None, None)
    meets_headroom = (
        best is not None
        and best_raw_remaining is not None
        and best_raw_remaining >= min_pct
    )

    return {
        "min_pro_remaining_pct": min_pct,
        "selected_slot": best["slot"] if meets_headroom and best is not None else None,
        "best_observed_pro_slot": best["slot"] if best is not None else None,
        "best_observed_pro_remaining_pct": best["remaining_pct"] if best is not None else None,
        "headroom_sufficient": meets_headroom,
        "earliest_pro_reset_at": min(pro_reset_epochs) if pro_reset_epochs else None,
        "billing_usd": "unknown",
        "remaining_tokens": None,
        "inspected_slots": inspected,
    }


def _extract_checkpoint_hardening(checkpoint: Mapping[str, Any]) -> dict[str, Any]:
    manifest = _as_mapping(checkpoint.get("manifest"))
    point_meta = _as_mapping(manifest.get("point_metadata"))
    native_session = _as_mapping(point_meta.get("native_session"))
    score_receipt = _as_mapping(point_meta.get("score_receipt"))
    paired_elig = _as_mapping(checkpoint.get("paired_eligibility"))
    if not paired_elig:
        paired_elig = _as_mapping(point_meta.get("paired_eligibility"))

    raw_paired = checkpoint.get("paired_eligible")
    if raw_paired is None:
        raw_paired = point_meta.get("paired_eligible")
    if raw_paired is None:
        raw_paired = paired_elig.get("paired_eligible")

    paired_reason = (
        _non_empty_str(checkpoint.get("paired_ineligible_reason"))
        or _non_empty_str(point_meta.get("paired_ineligible_reason"))
        or _non_empty_str(paired_elig.get("paired_ineligible_reason"))
    )
    judge_digest = (
        checkpoint.get("frozen_judge_digest")
        or point_meta.get("frozen_judge_digest")
        or score_receipt.get("frozen_judge_digest")
    )
    tool_sha = (
        checkpoint.get("tool_schema_sha256")
        or point_meta.get("tool_schema_sha256")
        or native_session.get("tool_schema_sha256")
    )
    raw_polarity = (
        checkpoint.get("score_polarity")
        or paired_elig.get("score_polarity")
        or point_meta.get("score_polarity")
    )
    return {
        "paired_eligible": raw_paired,
        "paired_ineligible_reason": paired_reason,
        "frozen_judge_digest": judge_digest,
        "tool_schema_sha256": tool_sha,
        "raw_score_polarity": raw_polarity,
    }


def _check_checkpoint_gate(checkpoint: Mapping[str, Any], *, mode: str) -> dict[str, Any]:
    blockers: list[str] = []
    extracted = _extract_checkpoint_hardening(checkpoint)

    if checkpoint.get("ok") is False or checkpoint.get("readiness_status") == "verification_failed":
        fail_reason = extracted["paired_ineligible_reason"] or "verification_failed"
        blockers.append(f"checkpoint_verification_failed:{fail_reason}")

    ckpt_sha = checkpoint.get("checkpoint_sha256")
    if not _is_hex64(ckpt_sha):
        blockers.append("invalid_or_missing_checkpoint_sha256")
    if checkpoint.get("entity_archive_verified") is not True:
        blockers.append("entity_archive_not_verified")
    if checkpoint.get("double_restore_score_match") is not True:
        blockers.append("double_restore_score_match_not_verified")
    if extracted["paired_eligible"] is not True:
        reason = extracted["paired_ineligible_reason"] or "paired_ineligible"
        blockers.append(f"checkpoint_not_paired_eligible:{reason}")

    judge_digest = extracted["frozen_judge_digest"]
    if mode == "formal_8h" and not _is_hex64(judge_digest):
        blockers.append("missing_or_invalid_frozen_judge_digest")

    raw_polarity = extracted["raw_score_polarity"]
    score_polarity: str | None = None
    if raw_polarity is not None:
        cleaned_pol = _non_empty_str(raw_polarity)
        if cleaned_pol in ("higher_is_better", "lower_is_better"):
            score_polarity = cleaned_pol
        else:
            blockers.append(f"invalid_score_polarity:{raw_polarity}")

    return {
        "passed": len(blockers) == 0,
        "blockers": blockers,
        "checkpoint_sha256": ckpt_sha if _is_hex64(ckpt_sha) else None,
        "frozen_judge_digest": judge_digest if _is_hex64(judge_digest) else None,
        "paired_eligible": extracted["paired_eligible"] is True,
        "score_polarity": score_polarity,
    }


def _check_single_factor_isolation(
    *,
    factor_name: str,
    baseline_arm: Mapping[str, Any],
    treatment_arm: Mapping[str, Any],
    checkpoint_sha256: str | None,
) -> dict[str, Any]:
    blockers: list[str] = []
    if factor_name not in CANONICAL_ABBA_FACTORS:
        blockers.append(f"unknown_abba_factor:{factor_name}")

    for field in ("model", "reasoning_effort", "budget_policy"):
        a_val = _non_empty_str(baseline_arm.get(field))
        b_val = _non_empty_str(treatment_arm.get(field))
        if a_val is None or b_val is None:
            blockers.append(f"missing_arm_invariant:{field}")
        elif a_val != b_val:
            blockers.append(f"mismatched_arm_invariant:{field}")

    a_ckpt = baseline_arm.get("checkpoint_sha256", checkpoint_sha256)
    b_ckpt = treatment_arm.get("checkpoint_sha256", checkpoint_sha256)
    if checkpoint_sha256 is not None and (a_ckpt != checkpoint_sha256 or b_ckpt != checkpoint_sha256):
        blockers.append("arm_checkpoint_sha256_mismatch")

    a_cfg = baseline_arm.get("factor_config")
    b_cfg = treatment_arm.get("factor_config")
    changed_keys: list[str] = []
    if not isinstance(a_cfg, Mapping) or not isinstance(b_cfg, Mapping):
        blockers.append("missing_factor_config_mapping")
    else:
        all_keys = set(a_cfg.keys()) | set(b_cfg.keys())
        changed_keys = sorted(k for k in all_keys if a_cfg.get(k) != b_cfg.get(k))
        if len(changed_keys) != 1:
            blockers.append(
                f"single_factor_violation:changed_keys={','.join(changed_keys) or 'none'}"
            )
        elif factor_name in CANONICAL_ABBA_FACTORS and changed_keys[0] != factor_name:
            blockers.append(
                f"changed_key_mismatch:expected={factor_name}:observed={changed_keys[0]}"
            )

    return {
        "passed": len(blockers) == 0,
        "blockers": blockers,
        "factor_name": factor_name,
        "changed_factor_keys": changed_keys,
    }


def _check_factor_specific_readiness(
    *,
    factor_name: str,
    checkpoint: Mapping[str, Any],
    factor_params: Mapping[str, Any],
    baseline_arm: Mapping[str, Any] = {},
    treatment_arm: Mapping[str, Any] = {},
    mode: str = "formal_8h",
) -> dict[str, Any]:
    blockers: list[str] = []
    details: dict[str, Any] = {}

    runtime_binding = _as_mapping(factor_params.get("runtime_binding"))
    worker_cli_runnable = (
        runtime_binding.get("worker_cli_runnable")
        if "worker_cli_runnable" in runtime_binding
        else factor_params.get("worker_cli_runnable")
    )
    wiring_status = _non_empty_str(
        runtime_binding.get("wiring_status")
        or runtime_binding.get("status")
        or factor_params.get("wiring_status")
    )
    if worker_cli_runnable is False:
        blockers.append(
            f"factor_runtime_not_worker_cli_runnable:{wiring_status or factor_name}"
        )
    elif wiring_status in ("always_on_in_core", "not_wired_on_turn_cli_path", "unwired"):
        blockers.append(f"factor_runtime_unwired:{wiring_status}")

    if factor_name == "auto_fold":
        watermark = _finite_float(factor_params.get("fold_watermark_tokens"))
        resume_ctx = _finite_float(factor_params.get("resume_context_tokens"))
        if watermark is None or watermark <= 0.0:
            blockers.append("invalid_fold_watermark_tokens")
        if resume_ctx is None or resume_ctx <= 0.0:
            blockers.append("missing_resume_context_tokens")
        elif watermark is not None and resume_ctx < watermark:
            blockers.append(
                f"auto_fold_below_watermark:{int(resume_ctx)}<{int(watermark)}"
            )

        sealed_tool_sha = _extract_checkpoint_hardening(checkpoint)["tool_schema_sha256"]
        resume_tool_sha = factor_params.get("resume_tool_schema_sha256")
        if _is_hex64(sealed_tool_sha):
            if not _is_hex64(resume_tool_sha):
                blockers.append("missing_resume_tool_schema_sha256")
            elif resume_tool_sha != sealed_tool_sha:
                blockers.append("tool_schema_drift_detected_before_auto_fold")
        elif mode == "formal_8h":
            blockers.append("missing_or_invalid_checkpoint_tool_schema_sha256")
            if not _is_hex64(resume_tool_sha):
                blockers.append("missing_resume_tool_schema_sha256")
        details = {
            "fold_watermark_tokens": watermark,
            "resume_context_tokens": resume_ctx,
            "tool_schema_matched": (
                resume_tool_sha == sealed_tool_sha
                if _is_hex64(sealed_tool_sha) and _is_hex64(resume_tool_sha)
                else None
            ),
        }

    elif factor_name == "stride":
        base_stride = _positive_int(factor_params.get("base_stride_turns"))
        treat_stride = _positive_int(factor_params.get("treatment_stride_turns"))
        raw_max_stride = factor_params.get("max_stride_turns")
        if raw_max_stride is None:
            max_stride = DEFAULT_MAX_STRIDE_TURNS
        else:
            parsed_max_stride = _positive_int(raw_max_stride)
            if parsed_max_stride is None:
                blockers.append("invalid_max_stride_turns")
                max_stride = DEFAULT_MAX_STRIDE_TURNS
            else:
                max_stride = parsed_max_stride
        a_cfg = _as_mapping(baseline_arm.get("factor_config"))
        b_cfg = _as_mapping(treatment_arm.get("factor_config"))
        arm_base_stride = _positive_int(a_cfg.get("stride"))
        arm_treat_stride = _positive_int(b_cfg.get("stride"))

        if base_stride is None or treat_stride is None:
            blockers.append("invalid_stride_turns")
        else:
            if base_stride == treat_stride:
                blockers.append("stride_treatment_identical_to_baseline")
        if arm_base_stride is None or arm_treat_stride is None:
            blockers.append("invalid_arm_stride_config")
        else:
            if arm_base_stride == arm_treat_stride:
                if "stride_treatment_identical_to_baseline" not in blockers:
                    blockers.append("stride_treatment_identical_to_baseline")
            if base_stride is not None and arm_base_stride != base_stride:
                blockers.append(f"stride_config_param_mismatch:baseline:{arm_base_stride}!={base_stride}")
            if treat_stride is not None and arm_treat_stride != treat_stride:
                blockers.append(f"stride_config_param_mismatch:treatment:{arm_treat_stride}!={treat_stride}")

        observed_strides = [v for v in (base_stride, treat_stride, arm_base_stride, arm_treat_stride) if v is not None]
        if any(v > max_stride for v in observed_strides):
            blockers.append(f"stride_exceeds_max_cap:{max_stride}")

        details = {
            "base_stride_turns": base_stride,
            "treatment_stride_turns": treat_stride,
            "arm_base_stride": arm_base_stride,
            "arm_treatment_stride": arm_treat_stride,
            "max_stride_turns": max_stride,
        }

    elif factor_name == "session_retrieval":
        hist_sha = checkpoint.get("visible_history_sha256")
        ev_count = _positive_int(checkpoint.get("event_count"))
        if not _is_hex64(hist_sha):
            blockers.append("missing_or_invalid_visible_history_sha256")
        if ev_count is None:
            blockers.append("empty_or_missing_session_history_event_count")

        hit_cap = _positive_int(factor_params.get("max_hit_chars")) or M4_MAX_HIT_CHARS
        search_cap = _positive_int(factor_params.get("max_search_total_chars")) or M4_MAX_SEARCH_TOTAL_CHARS
        slice_cap = _positive_int(factor_params.get("max_slice_chars")) or M4_MAX_READ_SLICE_CHARS
        if hit_cap > M4_MAX_HIT_CHARS:
            blockers.append(f"retrieval_hit_cap_exceeds_m4:{hit_cap}>{M4_MAX_HIT_CHARS}")
        if search_cap > M4_MAX_SEARCH_TOTAL_CHARS:
            blockers.append(f"retrieval_search_cap_exceeds_m4:{search_cap}>{M4_MAX_SEARCH_TOTAL_CHARS}")
        if slice_cap > M4_MAX_READ_SLICE_CHARS:
            blockers.append(f"retrieval_slice_cap_exceeds_m4:{slice_cap}>{M4_MAX_READ_SLICE_CHARS}")
        details = {
            "visible_history_sha256": hist_sha if _is_hex64(hist_sha) else None,
            "event_count": ev_count,
            "caps": {
                "max_hit_chars": hit_cap,
                "max_search_total_chars": search_cap,
                "max_slice_chars": slice_cap,
            },
        }

    elif factor_name == "turn_memory":
        isolated = factor_params.get("clone_private_memory_isolated")
        base_scope = _non_empty_str(factor_params.get("baseline_memory_scope"))
        treat_scope = _non_empty_str(factor_params.get("treatment_memory_scope"))
        if isolated is not True:
            blockers.append("turn_memory_not_clone_isolated")
        if base_scope is None or treat_scope is None:
            blockers.append("missing_turn_memory_scope_ids")
        elif base_scope == treat_scope:
            blockers.append("turn_memory_cross_arm_scope_collision")
        details = {
            "clone_private_memory_isolated": isolated is True,
            "baseline_memory_scope": base_scope,
            "treatment_memory_scope": treat_scope,
        }

    else:
        blockers.append(f"unsupported_factor_readiness:{factor_name}")

    if worker_cli_runnable is not None or wiring_status is not None:
        details["worker_cli_runnable"] = worker_cli_runnable
        details["wiring_status"] = wiring_status

    return {"passed": len(blockers) == 0, "blockers": blockers, "details": details}


def evaluate_abba_preflight(
    request: Mapping[str, Any],
    *,
    formal_slot_active_seconds_min: float = FORMAL_SLOT_ACTIVE_SECONDS_MIN,
    formal_min_pro_remaining_pct: float = DEFAULT_FORMAL_MIN_PRO_REMAINING_PCT,
    diagnostic_min_pro_remaining_pct: float = DEFAULT_DIAGNOSTIC_MIN_PRO_REMAINING_PCT,
) -> dict[str, Any]:
    """Run all 5 fail-closed preflight gates for one single-factor ABBA launch request."""
    campaign_id = _non_empty_str(request.get("campaign_id")) or "abba-preflight"
    factor_name = (_non_empty_str(request.get("factor_name")) or "unknown").lower()
    mode = (_non_empty_str(request.get("mode")) or "formal_8h").lower()
    if mode not in VALID_MODES:
        raise ValueError(f"mode must be one of {sorted(VALID_MODES)}")

    checkpoint = _as_mapping(request.get("checkpoint"))
    baseline_arm = _as_mapping(request.get("baseline_arm"))
    treatment_arm = _as_mapping(request.get("treatment_arm"))
    factor_params = _as_mapping(request.get("factor_params"))
    budget = _as_mapping(request.get("budget"))
    compute = _as_mapping(request.get("compute"))
    raw_pool = request.get("pool_observations")
    pool_obs: Sequence[Mapping[str, Any]] = (
        raw_pool if isinstance(raw_pool, Sequence) and not isinstance(raw_pool, (str, bytes)) else ()
    )

    # Gate 1: Checkpoint qualification & non-saturation.
    ckpt_gate = _check_checkpoint_gate(checkpoint, mode=mode)

    # Gate 2: Single-factor arm isolation.
    iso_gate = _check_single_factor_isolation(
        factor_name=factor_name,
        baseline_arm=baseline_arm,
        treatment_arm=treatment_arm,
        checkpoint_sha256=ckpt_gate["checkpoint_sha256"],
    )

    # Gate 3: Factor-specific production-path readiness.
    factor_gate = _check_factor_specific_readiness(
        factor_name=factor_name,
        checkpoint=checkpoint,
        factor_params=factor_params,
        baseline_arm=baseline_arm,
        treatment_arm=treatment_arm,
        mode=mode,
    )

    # Gate 4: Pure active compute budget floor.
    budget_blockers: list[str] = []
    slot_active_sec = _finite_float(budget.get("slot_active_compute_seconds"))
    excludes_non_active = budget.get("excludes_non_active_time") is True
    if slot_active_sec is None or slot_active_sec <= 0.0:
        budget_blockers.append("invalid_or_missing_slot_active_compute_seconds")
    elif mode == "formal_8h" and slot_active_sec < formal_slot_active_seconds_min:
        budget_blockers.append(
            f"formal_slot_active_below_8h_floor:{round(slot_active_sec, 1)}s<{round(formal_slot_active_seconds_min, 1)}s"
        )
    if not excludes_non_active:
        budget_blockers.append("non_active_time_not_excluded_from_budget")
    budget_gate = {
        "passed": len(budget_blockers) == 0,
        "blockers": budget_blockers,
        "mode": mode,
        "slot_active_compute_seconds": slot_active_sec,
        "block_active_compute_seconds": round(slot_active_sec * 4.0, 3) if slot_active_sec is not None else None,
        "formal_claim_eligible": mode == "formal_8h" and len(budget_blockers) == 0,
    }

    # Gate 5: Local authorized fixed subscription & Pro headroom.
    compute_blockers: list[str] = []
    origin = (_non_empty_str(compute.get("compute_origin")) or "").lower()
    if origin in FORBIDDEN_COMPUTE_ORIGINS:
        compute_blockers.append(f"forbidden_compute_origin:{origin}")
    elif origin not in ALLOWED_COMPUTE_ORIGINS:
        compute_blockers.append(f"unverified_compute_origin:{origin or 'missing'}")
    if compute.get("desktop_unchanged") is not True:
        compute_blockers.append("desktop_unchanged_not_true")

    min_pct = (
        formal_min_pro_remaining_pct if mode == "formal_8h" else diagnostic_min_pro_remaining_pct
    )
    pool_selection = select_best_local_pro_slot(pool_obs, min_remaining_pct=min_pct)
    if not pool_selection["headroom_sufficient"]:
        compute_blockers.append(
            "insufficient_pro_quota_headroom:"
            f"best={pool_selection['best_observed_pro_remaining_pct']}%"
            f"<required={min_pct}%"
        )

    pool_gate = {
        "passed": len(compute_blockers) == 0,
        "blockers": compute_blockers,
        "compute_origin": origin or None,
        "desktop_unchanged": compute.get("desktop_unchanged") is True,
        **pool_selection,
    }

    all_blockers: list[str] = [
        *ckpt_gate["blockers"],
        *iso_gate["blockers"],
        *factor_gate["blockers"],
        *budget_blockers,
        *compute_blockers,
    ]
    preflight_passed = len(all_blockers) == 0

    receipt: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "campaign_id": campaign_id,
        "factor_name": factor_name,
        "mode": mode,
        "preflight_passed": preflight_passed,
        "launch_recommended": preflight_passed,
        "formal_claim_eligible": preflight_passed and mode == "formal_8h",
        "execution_authority_granted": False,
        "launches_runs": False,
        "desktop_unchanged_required": True,
        "selected_pro_slot": pool_selection["selected_slot"] if preflight_passed else None,
        "earliest_pro_reset_at": pool_selection["earliest_pro_reset_at"],
        "blocker_count": len(all_blockers),
        "blockers": all_blockers,
        "gates": {
            "checkpoint_qualification": ckpt_gate,
            "single_factor_isolation": iso_gate,
            "factor_readiness": factor_gate,
            "active_compute_budget": budget_gate,
            "local_subscription_pool": pool_gate,
        },
    }
    assert_public_safe_payload(receipt, label="abba_preflight_receipt")
    return receipt


def render_preflight_markdown(receipt: Mapping[str, Any]) -> str:
    """Render concise public-safe Markdown summary of 4-factor ABBA preflight."""
    lines = [
        f"## ABBA Preflight Receipt (`{receipt['campaign_id']}` · `{receipt['factor_name']}` · `{receipt['mode']}`)",
        "",
        f"- **Preflight Passed:** `{receipt['preflight_passed']}` "
        f"(`formal_claim_eligible={receipt['formal_claim_eligible']}`, "
        f"`selected_pro_slot={receipt['selected_pro_slot']}`, "
        f"`earliest_pro_reset_at={receipt['earliest_pro_reset_at']}`)",
        f"- **Authority Boundary:** `execution_authority_granted={receipt['execution_authority_granted']}`, "
        f"`launches_runs={receipt['launches_runs']}`",
        "",
        "| Gate | Passed | Blockers |",
        "|---|---|---|",
    ]
    for gate_name, gate in receipt["gates"].items():
        blk = ", ".join(gate["blockers"]) if gate["blockers"] else "none"
        lines.append(f"| `{gate_name}` | `{gate['passed']}` | `{blk}` |")
    return "\n".join(lines)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run unified fail-closed 4-factor ABBA preflight checks."
    )
    sub = parser.add_subparsers(dest="command", required=True)
    chk = sub.add_parser("check", help="Evaluate one ABBA preflight request JSON.")
    chk.add_argument("--input", type=Path, required=True)
    chk.add_argument("--min-pro-remaining-pct", type=float, default=DEFAULT_FORMAL_MIN_PRO_REMAINING_PCT)
    chk.add_argument("--format", choices=("json", "markdown"), default="json")
    chk.add_argument("--output-json", type=Path, default=None)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    if args.command == "check":
        raw = json.loads(args.input.read_text(encoding="utf-8"))
        if not isinstance(raw, Mapping):
            raise ValueError("Preflight input JSON must be an object")
        receipt = evaluate_abba_preflight(
            raw,
            formal_min_pro_remaining_pct=args.min_pro_remaining_pct,
        )
        if args.output_json is not None:
            args.output_json.parent.mkdir(parents=True, exist_ok=True)
            args.output_json.write_text(
                json.dumps(receipt, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
            )
        if args.format == "markdown":
            print(render_preflight_markdown(receipt))
        else:
            print(json.dumps(receipt, indent=2, ensure_ascii=False))
        return 0 if receipt["preflight_passed"] else 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
