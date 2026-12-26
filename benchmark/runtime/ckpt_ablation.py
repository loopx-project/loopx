"""ABBA multi-arm single-factor ablation runner from one verified bench checkpoint.

Derives isolated continuation clones from a single ``checkpoint_sha256``, maps
arm switches onto existing Workbench/Core contracts (preserving explicit ``off``),
enforces local-subscription-only compute boundaries and fault-only early stops,
and summarizes post-checkpoint trajectories with strict attribution boundaries.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import statistics
import time
from typing import Any, Callable

from benchmark.runtime.bench_ckpt import (
    BENCH_CKPT_RESTORE_MODES,
    clone_exclusive_lock,
    restore_bench_ckpt,
    verify_bench_ckpt,
)
from benchmark.runtime.bench_ckpt_configs import (
    DEFAULT_FAULT_ONLY_STOP_POLICY,
    FORMAL_ABBA_SLOT_MIN_ACTIVE_SECONDS,
    TARGET_BENCHMARK_PROFILES,
)
from benchmark.runtime.codex import (
    CONTEXT_STRATEGY_MODES,
    LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV,
    LOOPX_BENCHMARK_SEMANTIC_UNIT_FOLD_ENV,
    normalize_semantic_unit_fold_json,
)


CKPT_ABLATION_PLAN_SCHEMA = "ckpt_ablation_plan_v0"
CKPT_ABLATION_SUMMARY_SCHEMA = "ckpt_ablation_summary_v0"

FOLD_MODES = ("off", "high_watermark")
SESSION_RETRIEVAL_MODES = ("off", "t_gated")
STRIDE_MODES = ("off", "evidence_conditioned_v1")
ATTRIBUTION_KINDS = ("baseline", "single_factor", "combined")
EVIDENCE_TIERS = ("deterministic_smoke", "long_horizon_real_subscription")
EXECUTION_INTERVAL_KINDS = (
    "active_compute",
    "quota_wait",
    "pause",
    "retry_backoff",
    "judge_scoring",
    "control_plane",
)
_EXCLUDED_NON_ACTIVE_INTERVAL_KINDS = frozenset(
    {"quota_wait", "pause", "retry_backoff", "judge_scoring"}
)

FORBIDDEN_EXTERNAL_API_ENV_VARS = (
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "DEEPSEEK_API_KEY",
    "OPENROUTER_API_KEY",
    "ARK_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "AZURE_OPENAI_API_KEY",
    "AWS_ACCESS_KEY_ID",
    "GCP_BILLING_ACCOUNT",
)


@dataclass(frozen=True)
class ArmSwitchContract:
    """Declarative switch bundle aligned with existing Core/Workbench contracts."""

    arm_id: str
    label: str
    attribution_kind: str
    factors: tuple[str, ...]
    fold_mode: str = "off"
    fold_high_watermark_ratio: float | None = None
    context_strategy_mode: str = "off"
    session_retrieval_mode: str = "off"
    turn_memory_enabled: bool = False
    stride_mode: str = "off"
    stagnation_selective_reset: bool = False

    def __post_init__(self) -> None:
        if self.attribution_kind not in ATTRIBUTION_KINDS:
            raise ValueError(f"attribution_kind must be one of {ATTRIBUTION_KINDS}")
        if self.fold_mode not in FOLD_MODES:
            raise ValueError(f"fold_mode must be one of {FOLD_MODES}")
        if self.fold_mode == "off" and self.fold_high_watermark_ratio is not None:
            raise ValueError("fold_high_watermark_ratio requires fold_mode=high_watermark")
        if self.fold_high_watermark_ratio is not None and not (0.0 < self.fold_high_watermark_ratio <= 1.0):
            raise ValueError("fold_high_watermark_ratio must be in (0, 1]")
        if self.context_strategy_mode not in CONTEXT_STRATEGY_MODES:
            raise ValueError(f"context_strategy_mode must be one of {CONTEXT_STRATEGY_MODES}")
        if self.session_retrieval_mode not in SESSION_RETRIEVAL_MODES:
            raise ValueError(f"session_retrieval_mode must be one of {SESSION_RETRIEVAL_MODES}")
        if type(self.turn_memory_enabled) is not bool:
            raise ValueError("turn_memory_enabled must be an explicit boolean")
        if self.stride_mode not in STRIDE_MODES:
            raise ValueError(f"stride_mode must be one of {STRIDE_MODES}")
        if type(self.stagnation_selective_reset) is not bool:
            raise ValueError("stagnation_selective_reset must be an explicit boolean")

        active_flags = self.active_switches()
        if self.attribution_kind == "baseline" and active_flags:
            raise ValueError(f"Baseline arm {self.arm_id} must keep all switches explicitly off; got {active_flags}")
        if self.attribution_kind == "single_factor" and len(self.factors) != 1:
            raise ValueError(f"Single-factor arm {self.arm_id} must declare exactly one factor")
        if self.attribution_kind == "combined" and len(self.factors) < 2:
            raise ValueError(f"Combined arm {self.arm_id} must declare at least two factors")

    def active_switches(self) -> list[str]:
        active: list[str] = []
        if self.fold_mode != "off":
            active.append(f"fold_mode={self.fold_mode}")
        if self.context_strategy_mode != "off":
            active.append(f"context_strategy_mode={self.context_strategy_mode}")
        if self.session_retrieval_mode != "off":
            active.append(f"session_retrieval_mode={self.session_retrieval_mode}")
        if self.turn_memory_enabled:
            active.append("turn_memory=on")
        if self.stride_mode != "off":
            active.append(f"stride_mode={self.stride_mode}")
        if self.stagnation_selective_reset:
            active.append("stagnation_selective_reset=on")
        return active

    def to_core_turn_execution_params(self) -> dict[str, Any]:
        """Project onto existing Core turn_execution_config + benchmark worker flags."""
        params: dict[str, Any] = {
            "cli_fold_mode": self.fold_mode,
            "context_strategy_mode": self.context_strategy_mode,
            "session_retrieval_mode": self.session_retrieval_mode,
            "turn_memory_enabled": self.turn_memory_enabled,
            "stride_mode": self.stride_mode,
            "stagnation_selective_reset": self.stagnation_selective_reset,
        }
        if self.fold_mode == "high_watermark":
            params["cli_semantic_unit_fold"] = {
                "enabled": True,
                "mode": "high_watermark",
                **(
                    {"high_watermark_ratio": self.fold_high_watermark_ratio}
                    if self.fold_high_watermark_ratio is not None
                    else {}
                ),
            }
        return params

    def resolve_worker_runtime_binding(self) -> dict[str, Any]:
        """Resolve real benchmark/runtime/worker.py env and Core product owners.

        Calls the live TS/Python product configuration owners directly instead of
        duplicating policy defaults, and reports any factor that is always-on in
        Core, requires local machine-config consent, or is unwired on the Turn
        CLI path so an ABBA slot cannot silently degrade into a baseline no-op.
        """
        from loopx.capabilities.context_strategy import resolve_context_strategy_config
        from loopx.capabilities.todo_replan_cadence.machine_defaults import LIVE_STRIDE_STRATEGY
        from loopx.capabilities.turn_execution_config import resolve_turn_execution_config_for_goal
        from loopx.capabilities.turn_memory.contract import TURN_MEMORY_CAPABILITY_ID

        params = self.to_core_turn_execution_params()
        raw_fold = params.get("cli_semantic_unit_fold")
        fold_json = (
            normalize_semantic_unit_fold_json(json.dumps(raw_fold, sort_keys=True))
            if raw_fold is not None
            else None
        )
        core_exec = resolve_turn_execution_config_for_goal(
            cli_fold_mode=self.fold_mode,
            cli_semantic_unit_fold=raw_fold,
            goal_policy={},
        )
        context_strategy = resolve_context_strategy_config(
            cli_mode=self.context_strategy_mode,
            goal_policy={},
        )

        worker_env: dict[str, str] = {
            LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV: str(context_strategy["mode"]),
        }
        if fold_json is not None:
            worker_env[LOOPX_BENCHMARK_SEMANTIC_UNIT_FOLD_ENV] = fold_json

        machine_config_requirements: list[str] = []
        if self.turn_memory_enabled:
            machine_config_requirements.append(TURN_MEMORY_CAPABILITY_ID.replace("-", "_"))

        unwired_or_always_on_factors: dict[str, str] = {}
        if self.stride_mode != "off":
            unwired_or_always_on_factors["stride_evidence_conditioned"] = (
                f"always_on_in_core:{LIVE_STRIDE_STRATEGY}"
            )
        if self.session_retrieval_mode != "off":
            unwired_or_always_on_factors["session_retrieval_t_gated"] = "not_wired_on_turn_cli_path"

        return {
            "arm_id": self.arm_id,
            "attribution_kind": self.attribution_kind,
            "worker_env": worker_env,
            "core_execution_config": core_exec,
            "context_strategy_config": context_strategy,
            "machine_config_requirements": machine_config_requirements,
            "unwired_or_always_on_factors": unwired_or_always_on_factors,
            "worker_cli_runnable": (
                not machine_config_requirements and not unwired_or_always_on_factors
            ),
        }


CANONICAL_ABLATION_ARMS: dict[str, ArmSwitchContract] = {
    "arm0_baseline": ArmSwitchContract(
        arm_id="arm0_baseline",
        label="Baseline (all off)",
        attribution_kind="baseline",
        factors=(),
        fold_mode="off",
        context_strategy_mode="off",
        session_retrieval_mode="off",
        turn_memory_enabled=False,
        stride_mode="off",
        stagnation_selective_reset=False,
    ),
    "arm1_auto_fold": ArmSwitchContract(
        arm_id="arm1_auto_fold",
        label="+Auto Fold (Long-Horizon Cache-Safe)",
        attribution_kind="single_factor",
        factors=("auto_fold_high_watermark",),
        fold_mode="high_watermark",
        fold_high_watermark_ratio=0.75,
        context_strategy_mode="off",
        session_retrieval_mode="off",
        turn_memory_enabled=False,
        stride_mode="off",
        stagnation_selective_reset=False,
    ),
    "arm2_session_retrieval": ArmSwitchContract(
        arm_id="arm2_session_retrieval",
        label="+Session Retrieval T_gated / Turn Memory",
        attribution_kind="combined",
        factors=("session_retrieval_t_gated", "turn_memory"),
        fold_mode="off",
        context_strategy_mode="off",
        session_retrieval_mode="t_gated",
        turn_memory_enabled=True,
        stride_mode="off",
        stagnation_selective_reset=False,
    ),
    "arm2a_session_retrieval_only": ArmSwitchContract(
        arm_id="arm2a_session_retrieval_only",
        label="+Session Retrieval T_gated (single-factor)",
        attribution_kind="single_factor",
        factors=("session_retrieval_t_gated",),
        fold_mode="off",
        context_strategy_mode="off",
        session_retrieval_mode="t_gated",
        turn_memory_enabled=False,
        stride_mode="off",
        stagnation_selective_reset=False,
    ),
    "arm2b_turn_memory_only": ArmSwitchContract(
        arm_id="arm2b_turn_memory_only",
        label="+Turn Memory (single-factor)",
        attribution_kind="single_factor",
        factors=("turn_memory",),
        fold_mode="off",
        context_strategy_mode="off",
        session_retrieval_mode="off",
        turn_memory_enabled=True,
        stride_mode="off",
        stagnation_selective_reset=False,
    ),
    "arm3_meta_decision": ArmSwitchContract(
        arm_id="arm3_meta_decision",
        label="+Meta-Decision Operators (Stride + Selective-Reset + Turn Memory)",
        attribution_kind="combined",
        factors=("stride_evidence_conditioned", "stagnation_selective_reset", "turn_memory"),
        fold_mode="off",
        context_strategy_mode="auto",
        session_retrieval_mode="off",
        turn_memory_enabled=True,
        stride_mode="evidence_conditioned_v1",
        stagnation_selective_reset=True,
    ),
    "arm3a_stride_only": ArmSwitchContract(
        arm_id="arm3a_stride_only",
        label="+Stride (single-factor)",
        attribution_kind="single_factor",
        factors=("stride_evidence_conditioned",),
        fold_mode="off",
        context_strategy_mode="off",
        session_retrieval_mode="off",
        turn_memory_enabled=False,
        stride_mode="evidence_conditioned_v1",
        stagnation_selective_reset=False,
    ),
    "arm3b_selective_reset_only": ArmSwitchContract(
        arm_id="arm3b_selective_reset_only",
        label="+Stagnation Selective-Reset (single-factor)",
        attribution_kind="single_factor",
        factors=("stagnation_selective_reset",),
        fold_mode="off",
        context_strategy_mode="auto",
        session_retrieval_mode="off",
        turn_memory_enabled=False,
        stride_mode="off",
        stagnation_selective_reset=True,
    ),
}

DEFAULT_FOUR_ARM_IDS = (
    "arm0_baseline",
    "arm1_auto_fold",
    "arm2_session_retrieval",
    "arm3_meta_decision",
)


@dataclass(frozen=True)
class FaultStopPolicy:
    """Restricts early stops strictly to verified runtime/scorer/coma faults."""

    abort_on_plateau: bool = False
    abort_on_dead_end: bool = False
    process_hang_seconds: int | None = None
    max_consecutive_scorer_crashes: int = 3
    stale_blocker_coma_turns: int = 5

    def __post_init__(self) -> None:
        if self.abort_on_plateau or self.abort_on_dead_end:
            raise ValueError(
                "FaultStopPolicy forbids aborting on normal exploration plateaus or dead ends"
            )
        if self.process_hang_seconds is not None and (
            type(self.process_hang_seconds) is not int or self.process_hang_seconds <= 0
        ):
            raise ValueError("process_hang_seconds must be a positive integer or None")
        if type(self.max_consecutive_scorer_crashes) is not int or self.max_consecutive_scorer_crashes < 1:
            raise ValueError("max_consecutive_scorer_crashes must be >= 1")
        if type(self.stale_blocker_coma_turns) is not int or self.stale_blocker_coma_turns < 2:
            raise ValueError("stale_blocker_coma_turns must be >= 2")

    def evaluate_fault(
        self,
        *,
        idle_seconds: float = 0.0,
        consecutive_scorer_crashes: int = 0,
        consecutive_stale_blocker_turns: int = 0,
    ) -> str | None:
        if self.process_hang_seconds is not None and idle_seconds >= self.process_hang_seconds:
            return "fault_process_hang"
        if consecutive_scorer_crashes >= self.max_consecutive_scorer_crashes:
            return "fault_scorer_crash"
        if consecutive_stale_blocker_turns >= self.stale_blocker_coma_turns:
            return "fault_stale_blocker_coma"
        return None


def enforce_local_subscription_only(
    env: dict[str, str],
    *,
    local_subscription_only: bool = True,
) -> dict[str, Any]:
    """Fail closed if pay-per-token commercial API keys are active in local-subscription mode."""
    if not isinstance(local_subscription_only, bool):
        raise ValueError("local_subscription_only must be a boolean")
    if not local_subscription_only:
        return {"enforced": False, "billing_usd_policy": "external_declared"}
    leaked = [
        key for key in FORBIDDEN_EXTERNAL_API_ENV_VARS
        if isinstance(env.get(key), str) and env[key].strip()
    ]
    if leaked:
        raise ValueError(
            "local_subscription_only_violation: forbidden pay-per-token commercial API environment "
            f"variable(s) present: {', '.join(sorted(leaked))}"
        )
    base_url = (env.get("OPENAI_BASE_URL") or "").strip()
    if base_url and not base_url.startswith(("http://127.0.0.1", "http://localhost")):
        raise ValueError(
            f"local_subscription_only_violation: external commercial base URL is forbidden: {base_url}"
        )
    return {
        "enforced": True,
        "allowed_providers": ["local_agy", "local_gpt_subscription_pool"],
        "billing_usd_policy": "unknown_for_fixed_subscription",
    }


def _require_non_negative_finite(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a non-negative finite number")
    numeric = float(value)
    if not math.isfinite(numeric) or numeric < 0.0:
        raise ValueError(f"{name} must be a non-negative finite number")
    return numeric


def compute_active_compute_accounting(
    slot_result: dict[str, Any],
    *,
    min_active_compute_seconds: int = 0,
) -> dict[str, Any]:
    """Compute pure active-compute seconds, strictly excluding wait/pause/retry/judge.

    Accepts either an ordered, non-overlapping ``execution_intervals`` ledger
    (each item ``{"kind", "start_s", "end_s"}``) or explicit non-negative
    duration scalars. Never promotes raw wall-clock time to verified active
    compute when active duration is omitted.
    """
    if isinstance(min_active_compute_seconds, bool) or not isinstance(min_active_compute_seconds, int):
        raise ValueError("min_active_compute_seconds must be a non-negative integer")
    if min_active_compute_seconds < 0:
        raise ValueError("min_active_compute_seconds must be a non-negative integer")

    intervals = slot_result.get("execution_intervals")
    if intervals is not None:
        if not isinstance(intervals, list):
            raise ValueError("execution_intervals must be a list of interval objects")
        totals: dict[str, float] = {kind: 0.0 for kind in EXECUTION_INTERVAL_KINDS}
        parsed: list[tuple[float, float, str]] = []
        for idx, item in enumerate(intervals):
            if not isinstance(item, dict):
                raise ValueError(f"execution_intervals[{idx}] must be an object")
            kind = item.get("kind")
            if kind not in EXECUTION_INTERVAL_KINDS:
                raise ValueError(
                    f"execution_intervals[{idx}].kind={kind!r} must be one of {EXECUTION_INTERVAL_KINDS}"
                )
            start_s = _require_non_negative_finite(item.get("start_s"), f"execution_intervals[{idx}].start_s")
            end_s = _require_non_negative_finite(item.get("end_s"), f"execution_intervals[{idx}].end_s")
            if end_s < start_s:
                raise ValueError(f"execution_intervals[{idx}] has end_s < start_s")
            parsed.append((start_s, end_s, str(kind)))
        parsed.sort(key=lambda row: (row[0], row[1]))
        prev_end = -1.0
        for start_s, end_s, kind in parsed:
            if prev_end >= 0.0 and start_s < prev_end - 1e-9:
                raise ValueError("execution_intervals must be non-overlapping")
            prev_end = max(prev_end, end_s)
            totals[kind] += end_s - start_s

        active_s = round(totals["active_compute"], 6)
        wait_s = round(totals["quota_wait"], 6)
        pause_s = round(totals["pause"], 6)
        retry_s = round(totals["retry_backoff"], 6)
        judge_s = round(totals["judge_scoring"], 6)
        ctrl_s = round(totals["control_plane"], 6)
        excluded_s = round(wait_s + pause_s + retry_s + judge_s, 6)
        return {
            "source": "execution_intervals",
            "active_compute_verified": True,
            "active_compute_seconds": active_s,
            "control_plane_seconds": ctrl_s,
            "excluded_wait_seconds": wait_s,
            "excluded_pause_seconds": pause_s,
            "excluded_retry_seconds": retry_s,
            "excluded_judge_seconds": judge_s,
            "excluded_non_active_seconds": excluded_s,
            "total_accounted_seconds": round(active_s + ctrl_s + excluded_s, 6),
            "min_active_compute_seconds": min_active_compute_seconds,
            "active_budget_met": active_s >= float(min_active_compute_seconds),
        }

    raw_active = slot_result.get("active_compute_seconds")
    wait_s = _require_non_negative_finite(slot_result.get("excluded_wait_seconds", 0.0), "excluded_wait_seconds")
    pause_s = _require_non_negative_finite(slot_result.get("excluded_pause_seconds", 0.0), "excluded_pause_seconds")
    retry_s = _require_non_negative_finite(slot_result.get("excluded_retry_seconds", 0.0), "excluded_retry_seconds")
    judge_s = _require_non_negative_finite(slot_result.get("excluded_judge_seconds", 0.0), "excluded_judge_seconds")
    ctrl_s = _require_non_negative_finite(slot_result.get("control_plane_seconds", 0.0), "control_plane_seconds")
    excluded_s = round(wait_s + pause_s + retry_s + judge_s, 6)
    if raw_active is None:
        return {
            "source": "unreported",
            "active_compute_verified": False,
            "active_compute_seconds": None,
            "control_plane_seconds": round(ctrl_s, 6),
            "excluded_wait_seconds": round(wait_s, 6),
            "excluded_pause_seconds": round(pause_s, 6),
            "excluded_retry_seconds": round(retry_s, 6),
            "excluded_judge_seconds": round(judge_s, 6),
            "excluded_non_active_seconds": excluded_s,
            "total_accounted_seconds": None,
            "min_active_compute_seconds": min_active_compute_seconds,
            "active_budget_met": min_active_compute_seconds == 0,
        }

    active_s = round(_require_non_negative_finite(raw_active, "active_compute_seconds"), 6)
    return {
        "source": "explicit_scalars",
        "active_compute_verified": True,
        "active_compute_seconds": active_s,
        "control_plane_seconds": round(ctrl_s, 6),
        "excluded_wait_seconds": round(wait_s, 6),
        "excluded_pause_seconds": round(pause_s, 6),
        "excluded_retry_seconds": round(retry_s, 6),
        "excluded_judge_seconds": round(judge_s, 6),
        "excluded_non_active_seconds": excluded_s,
        "total_accounted_seconds": round(active_s + ctrl_s + excluded_s, 6),
        "min_active_compute_seconds": min_active_compute_seconds,
        "active_budget_met": active_s >= float(min_active_compute_seconds),
    }


def evaluate_auto_fold_high_watermark(
    *,
    context_tokens: int | None,
    context_window: int | None,
    high_watermark_ratio: float | None = 0.75,
    high_watermark_tokens: int | None = None,
    revert_anchor_committed: bool = False,
    revert_anchor_trust_level: str | None = None,
    reverted_before_turn_id: str | None = None,
    receipt_sha256: str | None = None,
) -> dict[str, Any]:
    """Evaluate native codex-app-server Auto Fold high-watermark readiness.

    Mirrors ``loopx/control_plane/turn_driver/semantic_unit_fold_settlement.ts``:
    fails closed to ``retain_native_keep_raw`` when usage is below watermark or
    when a committed tool-trust revert anchor/receipt is absent.
    """
    tokens_int: int | None = (
        context_tokens
        if not isinstance(context_tokens, bool) and isinstance(context_tokens, int) and context_tokens > 0
        else None
    )
    window_int: int | None = (
        context_window
        if not isinstance(context_window, bool) and isinstance(context_window, int) and context_window > 0
        else None
    )
    if high_watermark_ratio is None and high_watermark_tokens is None:
        raise ValueError(
            "at least one of high_watermark_ratio or high_watermark_tokens must be configured"
        )
    if high_watermark_ratio is not None and (
        isinstance(high_watermark_ratio, bool)
        or not isinstance(high_watermark_ratio, (int, float))
        or not (0.0 < float(high_watermark_ratio) <= 1.0)
    ):
        raise ValueError("high_watermark_ratio must be in (0, 1] or None")
    if high_watermark_tokens is not None and (
        isinstance(high_watermark_tokens, bool)
        or not isinstance(high_watermark_tokens, int)
        or high_watermark_tokens <= 0
    ):
        raise ValueError("high_watermark_tokens must be a positive integer or None")

    usage_ratio = (
        round(tokens_int / window_int, 6)
        if tokens_int is not None and window_int is not None
        else None
    )
    threshold_tokens: int | None = None
    if high_watermark_ratio is not None and window_int is not None:
        threshold_tokens = math.ceil(window_int * float(high_watermark_ratio))
    if high_watermark_tokens is not None:
        threshold_tokens = (
            max(threshold_tokens, high_watermark_tokens)
            if threshold_tokens is not None
            else high_watermark_tokens
        )

    below_tokens = (
        high_watermark_tokens is not None
        and (tokens_int is None or tokens_int < high_watermark_tokens)
    )
    below_ratio = (
        high_watermark_ratio is not None
        and (
            tokens_int is None
            or window_int is None
            or (tokens_int / window_int) < float(high_watermark_ratio)
        )
    )
    watermark_crossed = not (below_tokens or below_ratio)

    anchor_valid = (
        revert_anchor_committed is True
        and revert_anchor_trust_level == "tool"
        and reverted_before_turn_id is None
    )
    receipt_clean = (
        receipt_sha256.strip()
        if isinstance(receipt_sha256, str) and receipt_sha256.strip()
        else None
    )

    if not anchor_valid:
        decision = "retain_native_keep_raw"
        fallback_reason: str | None = "missing_revert_anchor"
        activated = False
    elif not watermark_crossed:
        decision = "retain_native_keep_raw"
        fallback_reason = "context_below_high_watermark"
        activated = False
    elif receipt_clean is None:
        decision = "retain_native_keep_raw"
        fallback_reason = "missing_fold_receipt"
        activated = False
    else:
        decision = "committed"
        fallback_reason = None
        activated = True

    return {
        "decision": decision,
        "activated": activated,
        "watermark_crossed": watermark_crossed,
        "fallback_reason": fallback_reason,
        "context_tokens": tokens_int,
        "context_window": window_int,
        "usage_ratio": usage_ratio,
        "high_watermark_ratio": float(high_watermark_ratio) if high_watermark_ratio is not None else None,
        "threshold_tokens": threshold_tokens,
        "receipt_sha256": receipt_clean,
    }


def select_highest_headroom_subscription(
    snapshot: dict[str, Any],
    *,
    now: float | None = None,
    max_age_seconds: float = 120.0,
    allowed_slots: tuple[str, ...] = ("a", "b", "c", "d"),
) -> dict[str, Any]:
    """Select the authorized local Pro subscription with highest verified remaining %.

    Fails closed when desktop state was mutated, snapshots are stale, or no
    authorized Pro slot reports a finite usage percentage below 100%.
    """
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("accounts"), list):
        raise ValueError("snapshot must be an object containing an accounts list")
    if snapshot.get("desktop_unchanged") is not True:
        raise ValueError("subscription_selection_violation: desktop_unchanged must be verified true")
    if (
        isinstance(max_age_seconds, bool)
        or not isinstance(max_age_seconds, (int, float))
        or not math.isfinite(float(max_age_seconds))
        or float(max_age_seconds) <= 0.0
    ):
        raise ValueError("max_age_seconds must be a finite positive number")
    if now is None:
        check_now = time.time()
    elif isinstance(now, bool) or not isinstance(now, (int, float)) or not math.isfinite(float(now)):
        raise ValueError("now must be a finite timestamp or None")
    else:
        check_now = float(now)

    candidates: list[tuple[float, str]] = []
    observed_remaining: dict[str, float | None] = {}
    observed_statuses: dict[str, str] = {}
    for acct in snapshot["accounts"]:
        if not isinstance(acct, dict):
            continue
        slot = acct.get("slot")
        if not isinstance(slot, str) or slot not in allowed_slots:
            continue
        availability = str(acct.get("availability") or "unknown")
        plan_type = acct.get("plan_type")
        observed_statuses[slot] = f"{availability}:{plan_type}"
        observed_remaining[slot] = None
        if availability != "available" or plan_type != "pro":
            continue
        obs_at = acct.get("observed_at")
        if isinstance(obs_at, bool) or not isinstance(obs_at, (int, float)) or not math.isfinite(float(obs_at)):
            continue
        age = check_now - float(obs_at)
        if not (0.0 <= age <= float(max_age_seconds)):
            observed_statuses[slot] = "stale"
            continue
        used_values = [
            float(acct[key])
            for key in ("primary_used", "secondary_used")
            if acct.get(key) is not None
            and not isinstance(acct.get(key), bool)
            and isinstance(acct.get(key), (int, float))
            and math.isfinite(float(acct[key]))
        ]
        if not used_values or not all(0.0 <= val < 100.0 for val in used_values):
            continue
        remaining = round(100.0 - max(used_values), 4)
        observed_remaining[slot] = remaining
        candidates.append((remaining, slot))

    if not candidates:
        raise ValueError(
            f"no_verified_pro_subscription_available: observed={observed_statuses}"
        )

    # Prefer highest remaining percentage; break ties deterministically by slot name.
    candidates.sort(key=lambda item: (-item[0], item[1]))
    best_remaining, best_slot = candidates[0]
    return {
        "slot": best_slot,
        "remaining_percent": best_remaining,
        "remaining_tokens": None,
        "billing_usd": "unknown",
        "comparison_basis": "highest_verified_min_remaining_percent",
        "observed_at": snapshot.get("observed_at"),
        "refresh_before_launch": True,
        "desktop_unchanged": True,
        "candidate_remaining_percents": observed_remaining,
    }


def build_abba_schedule(
    *,
    checkpoint_sha256: str,
    arm_ids: list[str] | tuple[str, ...] = DEFAULT_FOUR_ARM_IDS,
    baseline_arm_id: str = "arm0_baseline",
    blocks: int = 1,
    restore_mode: str = "managed_runtime",
) -> dict[str, Any]:
    """Build a balanced ABBA execution schedule from one immutable checkpoint_sha256."""
    if restore_mode not in BENCH_CKPT_RESTORE_MODES:
        raise ValueError(f"restore_mode must be one of {BENCH_CKPT_RESTORE_MODES}")
    if type(blocks) is not int or blocks < 1 or blocks > 16:
        raise ValueError("blocks must be an integer between 1 and 16")
    if baseline_arm_id not in CANONICAL_ABLATION_ARMS:
        raise ValueError(f"Unknown baseline_arm_id: {baseline_arm_id}")
    if CANONICAL_ABLATION_ARMS[baseline_arm_id].attribution_kind != "baseline":
        raise ValueError(f"{baseline_arm_id} is not a baseline all-off arm")

    requested = list(arm_ids)
    if baseline_arm_id not in requested:
        requested = [baseline_arm_id, *requested]
    treatments = [aid for aid in requested if aid != baseline_arm_id]
    if not treatments:
        raise ValueError("ABBA schedule requires at least one treatment arm alongside baseline")
    for aid in treatments:
        if aid not in CANONICAL_ABLATION_ARMS:
            raise ValueError(f"Unknown arm_id: {aid}")

    slots: list[dict[str, Any]] = []
    slot_idx = 0
    for block_idx in range(1, blocks + 1):
        for treatment_id in treatments:
            pair_id = f"pair-b{block_idx}-{treatment_id}"
            sequence = (
                ("A1", baseline_arm_id),
                ("B1", treatment_id),
                ("B2", treatment_id),
                ("A2", baseline_arm_id),
            )
            for position, aid in sequence:
                slot_idx += 1
                contract = CANONICAL_ABLATION_ARMS[aid]
                slots.append({
                    "slot_index": slot_idx,
                    "block": block_idx,
                    "pair_id": pair_id,
                    "treatment_arm_id": treatment_id,
                    "abba_position": position,
                    "arm_id": aid,
                    "label": contract.label,
                    "attribution_kind": contract.attribution_kind,
                    "factors": list(contract.factors),
                    "restore_mode": restore_mode,
                    "switches": contract.to_core_turn_execution_params(),
                })

    plan = {
        "schema_version": CKPT_ABLATION_PLAN_SCHEMA,
        "checkpoint_sha256": checkpoint_sha256,
        "baseline_arm_id": baseline_arm_id,
        "treatment_arm_ids": treatments,
        "blocks": blocks,
        "restore_mode": restore_mode,
        "total_slots": len(slots),
        "fault_stop_policy": DEFAULT_FAULT_ONLY_STOP_POLICY,
        "slots": slots,
    }
    plan["plan_sha256"] = hashlib.sha256(
        json.dumps(plan, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return plan


def deterministic_smoke_arm_driver(
    slot: dict[str, Any],
    clone_info: dict[str, Any],
    checkpoint_info: dict[str, Any],
    *,
    turns: int = 4,
) -> dict[str, Any]:
    """Deterministic local smoke driver (<15m) that exercises real restored workspaces.

    This driver is strictly labeled ``deterministic_smoke`` and validates the
    end-to-end restore, lock isolation, switch propagation, scorer execution,
    dead-end repeat accounting, and summary pipeline. It never substitutes for
    real long-horizon subscription measurements.
    """
    workspace = Path(clone_info["workspace"])
    external_state = Path(clone_info["external_state"])
    switches = slot["switches"]
    dead_ends = list(checkpoint_info.get("dead_end_fingerprints", []))
    base_score = float(clone_info["restored_score"])
    score_receipt = checkpoint_info["manifest"]["point_metadata"]["score_receipt"]
    from benchmark.runtime.bench_ckpt import _materialize_scorer_argv, _run_independent_scorer

    scorer_argv = _materialize_scorer_argv(
        list(score_receipt["scorer_template_argv"]),
        workspace=workspace,
        external_state=external_state,
    )

    candidate_file = workspace / "candidate_state.json"
    current_state: dict[str, Any] = (
        json.loads(candidate_file.read_text(encoding="utf-8"))
        if candidate_file.is_file()
        else {"bonus": 0.0, "attempts": []}
    )
    trajectory: list[dict[str, Any]] = []
    attempted_fingerprints: list[str] = []
    execution_intervals: list[dict[str, Any]] = []
    clock_cursor = 0.0
    control_seconds = 0.0
    judge_seconds = 0.0
    active_seconds = 0.0
    total_wall_seconds = 0.0
    peak_context = 42000
    cold_prefill = 0
    cached_in = 0
    uncached_in = 0
    out_tokens = 0
    total_tool_calls = 0
    control_plane_tool_calls = 0
    total_context_tokens = 0
    control_plane_context_tokens = 0
    triggered_count = 0

    resolved_higher, _ = resolve_metric_direction(checkpoint_info)
    for turn_idx in range(1, turns + 1):
        t0 = time.monotonic()
        ctrl_t0 = time.monotonic()
        # Deterministic switch-sensitive probe behavior inside isolated workspace:
        has_retrieval_or_memory = (
            switches.get("session_retrieval_mode") == "t_gated"
            or bool(switches.get("turn_memory_enabled"))
        )
        has_fold = switches.get("cli_fold_mode") == "high_watermark"
        has_meta = (
            switches.get("stride_mode") == "evidence_conditioned_v1"
            or bool(switches.get("stagnation_selective_reset"))
        )

        # Simulate candidate attempt: baseline repeats one known dead-end on turn 1;
        # retrieval/memory/meta arms avoid repeating historical dead-ends.
        if turn_idx == 1 and dead_ends and not (has_retrieval_or_memory or has_meta):
            fp = dead_ends[0]
            delta_bonus = 0.0
        else:
            fp = f"cand-{slot['arm_id']}-slot{slot['slot_index']}-t{turn_idx}"
            delta_bonus = 2.0 + (1.0 if has_meta else 0.0) + (0.5 if has_retrieval_or_memory else 0.0)
        attempted_fingerprints.append(fp)
        ctrl_dt = max(time.monotonic() - ctrl_t0, 0.0005)
        control_seconds += ctrl_dt
        execution_intervals.append({
            "kind": "control_plane",
            "start_s": round(clock_cursor, 6),
            "end_s": round(clock_cursor + ctrl_dt, 6),
        })
        clock_cursor += ctrl_dt

        active_t0 = time.monotonic()
        current_state["bonus"] = round(float(current_state.get("bonus", 0.0)) + delta_bonus, 4)
        current_state.setdefault("attempts", []).append(fp)
        candidate_file.write_text(json.dumps(current_state, indent=2) + "\n", encoding="utf-8")
        active_dt = max(time.monotonic() - active_t0, 0.04)
        active_seconds += active_dt
        execution_intervals.append({
            "kind": "active_compute",
            "start_s": round(clock_cursor, 6),
            "end_s": round(clock_cursor + active_dt, 6),
        })
        clock_cursor += active_dt

        judge_t0 = time.monotonic()
        scored = _run_independent_scorer(scorer_argv, workspace=workspace, external_state=external_state)
        judge_dt = max(time.monotonic() - judge_t0, 0.005)
        judge_seconds += judge_dt
        execution_intervals.append({
            "kind": "judge_scoring",
            "start_s": round(clock_cursor, 6),
            "end_s": round(clock_cursor + judge_dt, 6),
        })
        clock_cursor += judge_dt

        turn_wall = max(time.monotonic() - t0, ctrl_dt + active_dt + judge_dt)
        total_wall_seconds += turn_wall

        ctx = 42000 + turn_idx * (6000 if not has_fold else 2500)
        if has_fold and turn_idx == 2:
            cold_prefill += 12000
            ctx = 28000
            triggered_count += 1
        elif (has_retrieval_or_memory or has_meta) and turn_idx == 1:
            triggered_count += 1
        peak_context = max(peak_context, ctx)
        cached_in += int(ctx * (0.82 if not (has_fold and turn_idx == 2) else 0.35))
        uncached_in += int(ctx * (0.18 if not (has_fold and turn_idx == 2) else 0.65))
        out_tokens += 1800
        total_tool_calls += 25
        control_plane_tool_calls += 1 if (has_fold or has_retrieval_or_memory or has_meta) else 0
        total_context_tokens += ctx
        control_plane_context_tokens += 600 if (has_fold or has_retrieval_or_memory or has_meta) else 0

        trajectory.append({
            "turn": turn_idx,
            "score": scored["score"],
            "score_delta_from_ckpt": round(
                _score_improvement_delta(float(scored["score"]), base_score, higher_is_better=resolved_higher),
                6,
            ),
            "candidate_fingerprint": fp,
            "repeated_historical_dead_end": fp in dead_ends,
            "context_tokens": ctx,
        })

    is_baseline = slot.get("attribution_kind") == "baseline"
    best_fn = max if resolved_higher else min
    return {
        "status": "completed",
        "stop_reason": "completed_budget",
        "effective_turns": turns,
        "trajectory": trajectory,
        "attempted_fingerprints": attempted_fingerprints,
        "final_score": trajectory[-1]["score"] if trajectory else base_score,
        "peak_score": best_fn((t["score"] for t in trajectory), default=base_score),
        "control_plane_seconds": round(control_seconds, 6),
        "active_compute_seconds": round(active_seconds, 6),
        "excluded_judge_seconds": round(judge_seconds, 6),
        "execution_intervals": execution_intervals,
        "total_wall_seconds": round(total_wall_seconds, 6),
        "total_tool_calls": total_tool_calls,
        "control_plane_tool_calls": control_plane_tool_calls,
        "total_context_tokens": total_context_tokens,
        "control_plane_context_tokens": control_plane_context_tokens,
        "mechanism_activation": {
            "activated": None if is_baseline else (triggered_count > 0),
            "triggered_count": triggered_count,
            "fallback_reasons": [],
            "receipts": [f"smoke:{slot['arm_id']}:t{triggered_count}"] if triggered_count else [],
        },
        "peak_context_tokens": peak_context,
        "cold_prefill_tokens": cold_prefill,
        "cached_input_tokens": cached_in,
        "uncached_input_tokens": uncached_in,
        "output_tokens": out_tokens,
        "billing_usd": "unknown",
        "driver_kind": "deterministic_smoke",
        "driver_name": "deterministic_smoke_arm_driver",
        "anomalies": [],
    }


setattr(deterministic_smoke_arm_driver, "_bench_driver_kind", "deterministic_smoke")


def _resolve_arm_driver(
    arm_driver: Callable[[dict[str, Any], dict[str, Any], dict[str, Any]], dict[str, Any]] | None,
) -> tuple[Callable[[dict[str, Any], dict[str, Any], dict[str, Any]], dict[str, Any]], str, str]:
    """Resolve effective arm driver together with its provenance kind and name."""
    if arm_driver is None:
        return (
            deterministic_smoke_arm_driver,
            "deterministic_smoke",
            "deterministic_smoke_arm_driver",
        )
    if not callable(arm_driver):
        raise ValueError("arm_driver must be callable when provided")

    # Unwrap functools.partial / decorator chains so wrapped smoke drivers cannot masquerade as real runs.
    seen: set[int] = set()
    cursor: Any = arm_driver
    is_smoke = False
    resolved_name = ""
    while cursor is not None and id(cursor) not in seen:
        seen.add(id(cursor))
        if not resolved_name:
            name = getattr(cursor, "__name__", None)
            if isinstance(name, str) and name:
                resolved_name = name
        if (
            cursor is deterministic_smoke_arm_driver
            or getattr(cursor, "_bench_driver_kind", None) == "deterministic_smoke"
            or getattr(cursor, "evidence_tier", None) == "deterministic_smoke"
        ):
            is_smoke = True
        next_cursor = getattr(cursor, "__wrapped__", None) or getattr(cursor, "func", None)
        cursor = next_cursor

    driver_kind = (
        "deterministic_smoke"
        if is_smoke
        else str(getattr(arm_driver, "_bench_driver_kind", "custom_external_driver"))
    )
    driver_name = resolved_name or type(arm_driver).__name__
    return arm_driver, driver_kind, driver_name


def _validate_driver_evidence_tier(*, evidence_tier: str, driver_kind: str, driver_name: str) -> None:
    if evidence_tier not in EVIDENCE_TIERS:
        raise ValueError(f"evidence_tier must be one of {EVIDENCE_TIERS}")
    if driver_kind == "deterministic_smoke" and evidence_tier != "deterministic_smoke":
        raise ValueError(
            f"evidence_tier_driver_mismatch: simulated driver '{driver_name}' "
            f"(driver_kind={driver_kind}) cannot emit evidence_tier={evidence_tier!r}; "
            "only 'deterministic_smoke' is permitted"
        )


def _compute_overhead_dimension(numerator: float | None, denominator: float | None) -> dict[str, Any]:
    if (
        numerator is None
        or denominator is None
        or isinstance(numerator, bool)
        or isinstance(denominator, bool)
        or not math.isfinite(float(numerator))
        or not math.isfinite(float(denominator))
        or float(numerator) < 0.0
        or float(denominator) <= 0.0
    ):
        return {
            "numerator": numerator,
            "denominator": denominator,
            "ratio": None,
            "under_5pct": None,
        }
    raw_ratio = float(numerator) / float(denominator)
    ratio = round(raw_ratio, 6)
    return {
        "numerator": round(numerator, 6) if isinstance(numerator, float) else numerator,
        "denominator": round(denominator, 6) if isinstance(denominator, float) else denominator,
        "ratio": ratio,
        "under_5pct": raw_ratio < 0.05,
    }


def _normalize_mechanism_activation(slot_result: dict[str, Any]) -> dict[str, Any]:
    obs = slot_result.get("auto_fold_observation")
    auto_fold_eval: dict[str, Any] | None = None
    if isinstance(obs, dict):
        auto_fold_eval = evaluate_auto_fold_high_watermark(
            context_tokens=obs.get("context_tokens"),
            context_window=obs.get("context_window"),
            high_watermark_ratio=obs.get("high_watermark_ratio", 0.75),
            high_watermark_tokens=obs.get("high_watermark_tokens"),
            revert_anchor_committed=obs.get("revert_anchor_committed") is True,
            revert_anchor_trust_level=obs.get("revert_anchor_trust_level"),
            reverted_before_turn_id=obs.get("reverted_before_turn_id"),
            receipt_sha256=obs.get("receipt_sha256"),
        )
    raw = slot_result.get("mechanism_activation")
    if not isinstance(raw, dict):
        if auto_fold_eval is not None:
            fb = [auto_fold_eval["fallback_reason"]] if auto_fold_eval["fallback_reason"] else []
            rc = [auto_fold_eval["receipt_sha256"]] if auto_fold_eval["activated"] and auto_fold_eval["receipt_sha256"] else []
            return {
                "activated": auto_fold_eval["activated"],
                "triggered_count": 1 if auto_fold_eval["activated"] else 0,
                "watermark_crossed": auto_fold_eval["watermark_crossed"],
                "fallback_reasons": fb,
                "receipts": rc,
                "auto_fold_evaluation": auto_fold_eval,
            }
        return {
            "activated": None,
            "triggered_count": 0,
            "watermark_crossed": None,
            "fallback_reasons": [],
            "receipts": [],
        }
    activated = raw.get("activated") if type(raw.get("activated")) is bool else None
    triggered = raw.get("triggered_count", 0)
    triggered_count = triggered if type(triggered) is int and triggered >= 0 else 0
    watermark_crossed = raw.get("watermark_crossed") if type(raw.get("watermark_crossed")) is bool else None
    fallback_reasons = [
        str(x) for x in (raw.get("fallback_reasons") or []) if isinstance(x, str) and x
    ]
    receipts = [str(x) for x in (raw.get("receipts") or []) if isinstance(x, str) and x]
    result: dict[str, Any] = {
        "activated": activated,
        "triggered_count": triggered_count,
        "watermark_crossed": watermark_crossed,
        "fallback_reasons": fallback_reasons,
        "receipts": receipts,
    }
    if auto_fold_eval is not None:
        result["auto_fold_evaluation"] = auto_fold_eval
        if result["watermark_crossed"] is None:
            result["watermark_crossed"] = auto_fold_eval["watermark_crossed"]
        if not auto_fold_eval["activated"]:
            result["activated"] = False
            if auto_fold_eval["fallback_reason"] and auto_fold_eval["fallback_reason"] not in result["fallback_reasons"]:
                result["fallback_reasons"].append(auto_fold_eval["fallback_reason"])
        elif result["activated"] is None:
            result["activated"] = True
            result["triggered_count"] = max(result["triggered_count"], 1)
    return result


def resolve_metric_direction(
    checkpoint_info: dict[str, Any],
    *,
    higher_is_better: bool | None = None,
) -> tuple[bool, str]:
    """Resolve score improvement direction without inverting lower-is-better tasks.

    Precedence: explicit ``higher_is_better`` arg (must agree with any declared
    checkpoint metadata), checkpoint/manifest metadata (``higher_is_better``,
    ``metric_direction``, or ``metric_unit`` suffix), ``TARGET_BENCHMARK_PROFILES``,
    then backward-compatible default ``higher_is_better=True``.
    """
    if higher_is_better is not None and type(higher_is_better) is not bool:
        raise ValueError("higher_is_better must be a boolean or None")

    manifest = checkpoint_info.get("manifest") if isinstance(checkpoint_info.get("manifest"), dict) else {}
    point_meta = manifest.get("point_metadata") if isinstance(manifest.get("point_metadata"), dict) else {}
    score_receipt = point_meta.get("score_receipt") if isinstance(point_meta.get("score_receipt"), dict) else {}
    paired_elig = point_meta.get("paired_eligibility") if isinstance(point_meta.get("paired_eligibility"), dict) else {}

    declared: set[bool] = set()
    for container in (checkpoint_info, paired_elig, score_receipt, point_meta):
        if "higher_is_better" in container and container["higher_is_better"] is not None:
            raw_hib = container["higher_is_better"]
            if type(raw_hib) is not bool:
                raise ValueError("checkpoint higher_is_better must be a boolean")
            declared.add(raw_hib)
        for dir_key in ("metric_direction", "score_polarity"):
            if dir_key in container and container[dir_key] is not None:
                raw_dir = container[dir_key]
                if raw_dir == "higher_is_better":
                    declared.add(True)
                elif raw_dir == "lower_is_better":
                    declared.add(False)
                else:
                    raise ValueError(
                        f"{dir_key} must be 'higher_is_better' or 'lower_is_better'; got {raw_dir!r}"
                    )
        raw_unit = container.get("metric_unit")
        if isinstance(raw_unit, str):
            unit_lower = raw_unit.strip().lower()
            if unit_lower.endswith("lower_is_better"):
                declared.add(False)
            elif unit_lower.endswith("higher_is_better"):
                declared.add(True)

    if len(declared) > 1:
        raise ValueError("metric_direction_conflict: checkpoint metadata declares conflicting score directions")

    metadata_dir = next(iter(declared)) if declared else None
    if higher_is_better is not None:
        if metadata_dir is not None and metadata_dir is not higher_is_better:
            raise ValueError(
                "metric_direction_conflict: explicit higher_is_better disagrees with checkpoint metadata"
            )
        resolved = higher_is_better
    elif metadata_dir is not None:
        resolved = metadata_dir
    else:
        task_id = checkpoint_info.get("task_id")
        profile = TARGET_BENCHMARK_PROFILES.get(str(task_id)) if isinstance(task_id, str) else None
        profile_hib = profile.get("higher_is_better") if isinstance(profile, dict) else None
        resolved = profile_hib if type(profile_hib) is bool else True

    return resolved, ("higher_is_better" if resolved else "lower_is_better")


def _score_improvement_delta(score: float, base_score: float, *, higher_is_better: bool) -> float:
    return (score - base_score) if higher_is_better else (base_score - score)


def summarize_ablation_results(
    *,
    plan: dict[str, Any],
    checkpoint_info: dict[str, Any],
    slot_results: list[dict[str, Any]],
    evidence_tier: str = "deterministic_smoke",
    driver_kind: str | None = None,
    driver_name: str | None = None,
    cache_read_discount: float = 0.1,
    min_active_compute_seconds: int | None = None,
    higher_is_better: bool | None = None,
) -> dict[str, Any]:
    """Aggregate per-arm and ABBA-paired post-checkpoint metrics and overhead checks."""
    if evidence_tier not in EVIDENCE_TIERS:
        raise ValueError(f"evidence_tier must be one of {EVIDENCE_TIERS}")
    effective_min_active = (
        (
            FORMAL_ABBA_SLOT_MIN_ACTIVE_SECONDS
            if evidence_tier == "long_horizon_real_subscription"
            else 0
        )
        if min_active_compute_seconds is None
        else min_active_compute_seconds
    )
    if isinstance(effective_min_active, bool) or not isinstance(effective_min_active, int) or effective_min_active < 0:
        raise ValueError("min_active_compute_seconds must be a non-negative integer")
    slot_driver_kinds = {
        str(r["driver_kind"]) for r in slot_results if isinstance(r.get("driver_kind"), str) and r["driver_kind"]
    }
    slot_driver_names = {
        str(r["driver_name"]) for r in slot_results if isinstance(r.get("driver_name"), str) and r["driver_name"]
    }
    effective_driver_kind = driver_kind or (
        next(iter(slot_driver_kinds)) if len(slot_driver_kinds) == 1 else (
            "deterministic_smoke" if "deterministic_smoke" in slot_driver_kinds else "unknown"
        )
    )
    effective_driver_name = driver_name or (
        next(iter(slot_driver_names)) if len(slot_driver_names) == 1 else (
            "deterministic_smoke_arm_driver"
            if "deterministic_smoke_arm_driver" in slot_driver_names
            else "unknown"
        )
    )
    if (
        effective_driver_kind == "deterministic_smoke"
        or "deterministic_smoke" in slot_driver_kinds
        or "deterministic_smoke_arm_driver" in slot_driver_names
    ):
        _validate_driver_evidence_tier(
            evidence_tier=evidence_tier,
            driver_kind="deterministic_smoke",
            driver_name=effective_driver_name,
        )
    base_score = float(checkpoint_info["score"])
    resolved_higher, resolved_direction = resolve_metric_direction(
        checkpoint_info, higher_is_better=higher_is_better
    )
    dead_ends = set(checkpoint_info.get("dead_end_fingerprints", []))

    enriched_slots: list[dict[str, Any]] = []
    for entry in slot_results:
        acct = compute_active_compute_accounting(
            entry, min_active_compute_seconds=effective_min_active
        )
        mech = _normalize_mechanism_activation(entry)
        enriched = dict(entry)
        enriched["active_compute_accounting"] = acct
        enriched["mechanism_activation"] = mech
        enriched_slots.append(enriched)

    by_arm: dict[str, list[dict[str, Any]]] = {}
    for entry in enriched_slots:
        by_arm.setdefault(entry["arm_id"], []).append(entry)

    arm_summaries: dict[str, dict[str, Any]] = {}
    for arm_id, rows in sorted(by_arm.items()):
        contract = CANONICAL_ABLATION_ARMS[arm_id]
        net_deltas = [
            _score_improvement_delta(float(r["peak_score"]), base_score, higher_is_better=resolved_higher)
            for r in rows
        ]
        final_deltas = [
            _score_improvement_delta(float(r["final_score"]), base_score, higher_is_better=resolved_higher)
            for r in rows
        ]
        total_attempts = sum(len(r.get("attempted_fingerprints", [])) for r in rows)
        repeated_attempts = sum(
            sum(1 for fp in r.get("attempted_fingerprints", []) if fp in dead_ends)
            for r in rows
        )
        ctrl_sec = sum(float(r["active_compute_accounting"]["control_plane_seconds"]) for r in rows)
        wall_sec = sum(float(r.get("total_wall_seconds", 0.0)) for r in rows)
        active_values = [
            r["active_compute_accounting"]["active_compute_seconds"]
            for r in rows
            if r["active_compute_accounting"]["active_compute_verified"]
            and r["active_compute_accounting"]["active_compute_seconds"] is not None
        ]
        all_active_verified = len(active_values) == len(rows) and len(rows) > 0
        active_total = round(sum(active_values), 6) if all_active_verified else None
        min_slot_active = round(min(active_values), 6) if all_active_verified else None
        excluded_non_active_total = round(
            sum(float(r["active_compute_accounting"]["excluded_non_active_seconds"]) for r in rows),
            6,
        )
        formal_slot_floor = max(effective_min_active, FORMAL_ABBA_SLOT_MIN_ACTIVE_SECONDS)
        formal_active_budget_met = (
            evidence_tier == "long_horizon_real_subscription"
            and all_active_verified
            and all(
                bool(r["active_compute_accounting"]["active_budget_met"])
                and float(r["active_compute_accounting"]["active_compute_seconds"]) >= float(formal_slot_floor)
                for r in rows
            )
        )
        overhead_ratio = (ctrl_sec / wall_sec) if wall_sec > 0 else 0.0

        wall_dim_denom = (
            round(active_total + ctrl_sec, 6)
            if (all_active_verified and active_total is not None and active_total > 0)
            else None
        )
        wall_dim = _compute_overhead_dimension(ctrl_sec if wall_dim_denom is not None else None, wall_dim_denom)

        has_tool_telemetry = all(
            not isinstance(r.get("total_tool_calls"), bool)
            and isinstance(r.get("total_tool_calls"), int)
            and r.get("total_tool_calls", 0) >= 0
            and not isinstance(r.get("control_plane_tool_calls"), bool)
            and isinstance(r.get("control_plane_tool_calls"), int)
            and r.get("control_plane_tool_calls", 0) >= 0
            for r in rows
        ) and len(rows) > 0
        tool_num = sum(int(r["control_plane_tool_calls"]) for r in rows) if has_tool_telemetry else None
        tool_den = sum(int(r["total_tool_calls"]) for r in rows) if has_tool_telemetry else None
        tool_dim = _compute_overhead_dimension(tool_num, tool_den)

        has_ctx_telemetry = all(
            not isinstance(r.get("total_context_tokens"), bool)
            and isinstance(r.get("total_context_tokens"), int)
            and r.get("total_context_tokens", 0) >= 0
            and not isinstance(r.get("control_plane_context_tokens"), bool)
            and isinstance(r.get("control_plane_context_tokens"), int)
            and r.get("control_plane_context_tokens", 0) >= 0
            for r in rows
        ) and len(rows) > 0
        ctx_num = sum(int(r["control_plane_context_tokens"]) for r in rows) if has_ctx_telemetry else None
        ctx_den = sum(int(r["total_context_tokens"]) for r in rows) if has_ctx_telemetry else None
        ctx_dim = _compute_overhead_dimension(ctx_num, ctx_den)

        dims = {
            "wall_seconds": wall_dim,
            "tool_calls": tool_dim,
            "context_tokens": ctx_dim,
        }
        measured_dims = [name for name, d in dims.items() if d["ratio"] is not None]
        unknown_dims = [name for name, d in dims.items() if d["ratio"] is None]
        control_plane_3d_overhead = {
            **dims,
            "measured_dimensions": measured_dims,
            "unknown_dimensions": unknown_dims,
            "all_measured_under_5pct": (
                all(bool(dims[name]["under_5pct"]) for name in measured_dims)
                if measured_dims
                else None
            ),
            "all_three_verified_under_5pct": (
                len(unknown_dims) == 0
                and all(bool(dims[name]["under_5pct"]) for name in dims)
            ),
        }

        activated_slots = sum(1 for r in rows if r["mechanism_activation"]["activated"] is True)
        unactivated_slots = sum(1 for r in rows if r["mechanism_activation"]["activated"] is False)
        unknown_mech_slots = sum(1 for r in rows if r["mechanism_activation"]["activated"] is None)

        cached_in = sum(int(r.get("cached_input_tokens", 0)) for r in rows)
        uncached_in = sum(int(r.get("uncached_input_tokens", 0)) for r in rows)
        out_tok = sum(int(r.get("output_tokens", 0)) for r in rows)
        cold_prefill = sum(int(r.get("cold_prefill_tokens", 0)) for r in rows)
        cache_aware_input = round(uncached_in + cache_read_discount * cached_in, 2)
        billing_values = {r.get("billing_usd", "unknown") for r in rows}
        billing_usd: Any = "unknown"
        if (
            all(
                not isinstance(v, bool)
                and isinstance(v, (int, float))
                and math.isfinite(float(v))
                and float(v) >= 0.0
                for v in billing_values
            )
            and billing_values
        ):
            billing_usd = round(sum(float(r["billing_usd"]) for r in rows), 6)

        arm_summaries[arm_id] = {
            "arm_id": arm_id,
            "label": contract.label,
            "attribution_kind": contract.attribution_kind,
            "factors": list(contract.factors),
            "switches": contract.to_core_turn_execution_params(),
            "slot_count": len(rows),
            "effective_turns_total": sum(int(r.get("effective_turns", 0)) for r in rows),
            "checkpoint_score": base_score,
            "mean_peak_post_ckpt_delta": round(statistics.fmean(net_deltas), 6) if net_deltas else 0.0,
            "mean_final_post_ckpt_delta": round(statistics.fmean(final_deltas), 6) if final_deltas else 0.0,
            "dead_end_attempts": repeated_attempts,
            "total_post_ckpt_attempts": total_attempts,
            "dead_end_repeat_rate": round(repeated_attempts / total_attempts, 6) if total_attempts else 0.0,
            "control_plane_seconds": round(ctrl_sec, 6),
            "total_wall_seconds": round(wall_sec, 6),
            "active_compute_seconds_total": active_total,
            "min_slot_active_compute_seconds": min_slot_active,
            "excluded_non_active_seconds_total": excluded_non_active_total,
            "min_active_compute_seconds_required": effective_min_active,
            "formal_active_budget_met": formal_active_budget_met,
            "control_plane_overhead_ratio": round(overhead_ratio, 6),
            "control_plane_under_5pct": (overhead_ratio < 0.05) if wall_sec > 0 else False,
            "control_plane_3d_overhead": control_plane_3d_overhead,
            "mechanism_activated_slots": activated_slots,
            "mechanism_unactivated_slots": unactivated_slots,
            "mechanism_unknown_slots": unknown_mech_slots,
            "peak_context_tokens": max((int(r.get("peak_context_tokens", 0)) for r in rows), default=0),
            "cold_prefill_tokens": cold_prefill,
            "cached_input_tokens": cached_in,
            "uncached_input_tokens": uncached_in,
            "output_tokens": out_tok,
            "cache_aware_effective_input_tokens": cache_aware_input,
            "billing_usd": billing_usd,
            "stop_reasons": sorted({str(r.get("stop_reason", "unknown")) for r in rows}),
            "anomalies": [a for r in rows for a in r.get("anomalies", [])],
        }

    # ABBA paired comparisons per pair_id (mean(B1, B2) - mean(A1, A2))
    planned_slots_by_pair: dict[str, list[dict[str, Any]]] = {}
    for planned_slot in plan.get("slots") or []:
        if isinstance(planned_slot, dict) and isinstance(planned_slot.get("pair_id"), str):
            planned_slots_by_pair.setdefault(planned_slot["pair_id"], []).append(planned_slot)

    pairs_by_id: dict[str, list[dict[str, Any]]] = {}
    for entry in enriched_slots:
        pairs_by_id.setdefault(entry["pair_id"], []).append(entry)

    required_positions = ("A1", "B1", "B2", "A2")
    abba_pairs: list[dict[str, Any]] = []
    counterexamples: list[dict[str, Any]] = []
    for pair_id, rows in sorted(pairs_by_id.items()):
        a_rows = [r for r in rows if r["abba_position"] in {"A1", "A2"}]
        b_rows = [r for r in rows if r["abba_position"] in {"B1", "B2"}]
        if not a_rows or not b_rows:
            continue
        treatment_id = b_rows[0]["arm_id"]
        slot_integrity_anomalies: list[str] = []
        pos_counts: dict[str, int] = {}
        slot_idx_counts: dict[Any, int] = {}
        observed_triples: list[tuple[Any, Any, Any]] = []
        for r in rows:
            pos = str(r.get("abba_position") or "")
            pos_counts[pos] = pos_counts.get(pos, 0) + 1
            s_idx = r.get("slot_index")
            slot_idx_counts[s_idx] = slot_idx_counts.get(s_idx, 0) + 1
            observed_triples.append((s_idx, pos, r.get("arm_id")))
        missing_pos = [p for p in required_positions if pos_counts.get(p, 0) == 0]
        if missing_pos:
            slot_integrity_anomalies.append("missing_abba_positions:" + ",".join(missing_pos))
        dup_pos = sorted(p for p, cnt in pos_counts.items() if cnt > 1)
        if dup_pos:
            slot_integrity_anomalies.append("duplicate_abba_positions:" + ",".join(dup_pos))
        extra_pos = sorted(p for p in pos_counts if p not in required_positions)
        if extra_pos:
            slot_integrity_anomalies.append("unexpected_abba_positions:" + ",".join(extra_pos))
        dup_idx = sorted(str(i) for i, cnt in slot_idx_counts.items() if cnt > 1)
        if dup_idx:
            slot_integrity_anomalies.append("duplicate_slot_index:" + ",".join(dup_idx))
        planned_rows = planned_slots_by_pair.get(pair_id, [])
        if not planned_rows:
            slot_integrity_anomalies.append("unplanned_pair_id")
        else:
            expected_triples = [
                (s.get("slot_index"), str(s.get("abba_position") or ""), s.get("arm_id"))
                for s in planned_rows
            ]
            if sorted(observed_triples, key=str) != sorted(expected_triples, key=str):
                slot_integrity_anomalies.append("plan_slot_identity_mismatch")
        abba_slot_integrity_ok = len(slot_integrity_anomalies) == 0

        a_delta = statistics.fmean(
            _score_improvement_delta(float(r["peak_score"]), base_score, higher_is_better=resolved_higher)
            for r in a_rows
        )
        b_delta = statistics.fmean(
            _score_improvement_delta(float(r["peak_score"]), base_score, higher_is_better=resolved_higher)
            for r in b_rows
        )
        paired_gain = round(b_delta - a_delta, 6)
        a_repeat = statistics.fmean(
            (sum(1 for fp in r.get("attempted_fingerprints", []) if fp in dead_ends) / max(1, len(r.get("attempted_fingerprints", []))))
            for r in a_rows
        )
        b_repeat = statistics.fmean(
            (sum(1 for fp in r.get("attempted_fingerprints", []) if fp in dead_ends) / max(1, len(r.get("attempted_fingerprints", []))))
            for r in b_rows
        )
        formal_slot_floor = max(effective_min_active, FORMAL_ABBA_SLOT_MIN_ACTIVE_SECONDS)
        pair_active_met = (
            evidence_tier == "long_horizon_real_subscription"
            and abba_slot_integrity_ok
            and len(rows) == 4
            and all(
                r["active_compute_accounting"]["active_compute_verified"]
                and r["active_compute_accounting"]["active_budget_met"]
                and float(r["active_compute_accounting"]["active_compute_seconds"]) >= float(formal_slot_floor)
                for r in rows
            )
        )
        b_states = [r["mechanism_activation"]["activated"] for r in b_rows]
        if all(s is True for s in b_states):
            treatment_activated: bool | None = True
        elif any(s is False for s in b_states):
            treatment_activated = False
        else:
            treatment_activated = None

        formal_eligible = (
            evidence_tier == "long_horizon_real_subscription"
            and abba_slot_integrity_ok
            and pair_active_met
            and treatment_activated is True
        )
        pair_record = {
            "pair_id": pair_id,
            "treatment_arm_id": treatment_id,
            "attribution_kind": CANONICAL_ABLATION_ARMS[treatment_id].attribution_kind,
            "baseline_mean_delta": round(a_delta, 6),
            "treatment_mean_delta": round(b_delta, 6),
            "abba_paired_net_gain": paired_gain,
            "baseline_dead_end_repeat_rate": round(a_repeat, 6),
            "treatment_dead_end_repeat_rate": round(b_repeat, 6),
            "dead_end_repeat_rate_reduction": round(a_repeat - b_repeat, 6),
            "abba_slot_integrity_ok": abba_slot_integrity_ok,
            "slot_integrity_anomalies": slot_integrity_anomalies,
            "qualification": "formal_abba" if formal_eligible else "diagnostic_only",
            "formal_active_budget_met": pair_active_met,
            "treatment_mechanism_activated": treatment_activated,
            "formal_eligible": formal_eligible,
        }
        abba_pairs.append(pair_record)
        if paired_gain <= 0:
            counterexamples.append({
                "pair_id": pair_id,
                "treatment_arm_id": treatment_id,
                "abba_paired_net_gain": paired_gain,
                "note": "non_positive_post_ckpt_gain_retained",
            })
        if not abba_slot_integrity_ok:
            counterexamples.append({
                "pair_id": pair_id,
                "treatment_arm_id": treatment_id,
                "anomalies": slot_integrity_anomalies,
                "note": "incomplete_or_duplicate_abba_slots_diagnostic_only",
            })
        elif evidence_tier == "long_horizon_real_subscription" and not pair_active_met:
            counterexamples.append({
                "pair_id": pair_id,
                "treatment_arm_id": treatment_id,
                "min_active_compute_seconds_required": effective_min_active,
                "note": "short_active_compute_diagnostic_only",
            })
        if treatment_activated is False:
            counterexamples.append({
                "pair_id": pair_id,
                "treatment_arm_id": treatment_id,
                "note": "treatment_mechanism_unactivated",
            })

    all_under_5pct = all(item["control_plane_under_5pct"] for item in arm_summaries.values())
    all_3d_verified = all(
        item["control_plane_3d_overhead"]["all_three_verified_under_5pct"]
        for item in arm_summaries.values()
    )
    all_formal_eligible = bool(abba_pairs) and all(p["formal_eligible"] for p in abba_pairs)
    return {
        "schema_version": CKPT_ABLATION_SUMMARY_SCHEMA,
        "evidence_tier": evidence_tier,
        "driver_kind": effective_driver_kind,
        "driver_name": effective_driver_name,
        "checkpoint_sha256": plan["checkpoint_sha256"],
        "plan_sha256": plan["plan_sha256"],
        "task_id": checkpoint_info["task_id"],
        "stage": checkpoint_info["stage"],
        "checkpoint_score": base_score,
        "higher_is_better": resolved_higher,
        "metric_direction": resolved_direction,
        "min_active_compute_seconds_required": effective_min_active,
        "all_arms_control_plane_under_5pct": all_under_5pct,
        "all_arms_control_plane_3d_verified_under_5pct": all_3d_verified,
        "all_pairs_formal_eligible": all_formal_eligible,
        "arms": arm_summaries,
        "abba_pairs": abba_pairs,
        "counterexamples": counterexamples,
        "slots": enriched_slots,
    }


def render_ablation_markdown(summary: dict[str, Any]) -> str:
    lines = [
        f"# Checkpoint ABBA Ablation Summary (`{summary['task_id']}` / `{summary['stage']}`)",
        "",
        f"- **Evidence Tier**: `{summary['evidence_tier']}`",
        f"- **Driver**: `{summary.get('driver_name', 'unknown')}` (`{summary.get('driver_kind', 'unknown')}`)",
        f"- **Checkpoint SHA-256**: `{summary['checkpoint_sha256']}`",
        f"- **Checkpoint Score**: `{summary['checkpoint_score']}`",
        f"- **Metric Direction**: `{summary.get('metric_direction', 'higher_is_better')}`",
        f"- **Min Active Compute / Slot**: `{summary.get('min_active_compute_seconds_required', 0)}s`",
        f"- **All Pairs Formal Eligible**: `{summary.get('all_pairs_formal_eligible', False)}`",
        f"- **All Arms Control-Plane < 5% (wall / 3D)**: `{summary['all_arms_control_plane_under_5pct']}` / `{summary.get('all_arms_control_plane_3d_verified_under_5pct', False)}`",
        "",
        "| Arm | Attribution | Peak Delta | Dead-End Repeat | Active s | Ctrl Overhead | 3D <5% | Mech Active | Peak Ctx | Cold Prefill | Cache-Aware In | Billing USD |",
        "|---|---|---:|---:|---:|---:|:---:|---|---:|---:|---:|---|",
    ]
    for arm in summary["arms"].values():
        active_disp = (
            f"{arm['active_compute_seconds_total']:.1f}"
            if arm.get("active_compute_seconds_total") is not None
            else "unknown"
        )
        d3 = arm.get("control_plane_3d_overhead") or {}
        d3_disp = "PASS" if d3.get("all_three_verified_under_5pct") else (
            "PARTIAL" if d3.get("all_measured_under_5pct") else "FAIL"
        )
        mech_disp = f"{arm.get('mechanism_activated_slots', 0)}/{arm['slot_count']}"
        lines.append(
            f"| `{arm['arm_id']}` | `{arm['attribution_kind']}` | {arm['mean_peak_post_ckpt_delta']:+.4f} | "
            f"{arm['dead_end_repeat_rate']:.1%} | {active_disp} | {arm['control_plane_overhead_ratio']:.2%} | "
            f"{d3_disp} | {mech_disp} | {arm['peak_context_tokens']} | "
            f"{arm['cold_prefill_tokens']} | {arm['cache_aware_effective_input_tokens']} | `{arm['billing_usd']}` |"
        )
    lines.extend(["", "## ABBA Paired Deltas vs Baseline", ""])
    for pair in summary["abba_pairs"]:
        lines.append(
            f"- `{pair['pair_id']}` (`{pair['attribution_kind']}`): "
            f"net_gain=`{pair['abba_paired_net_gain']:+.4f}`, "
            f"dead_end_repeat_reduction=`{pair['dead_end_repeat_rate_reduction']:+.1%}`, "
            f"formal_eligible=`{pair.get('formal_eligible', False)}`, "
            f"mechanism_activated=`{pair.get('treatment_mechanism_activated')}`"
        )
    return "\n".join(lines) + "\n"


def run_ckpt_ablation(
    *,
    checkpoint_root: Path,
    expected_sha256: str,
    output_dir: Path,
    arm_ids: list[str] | tuple[str, ...] = DEFAULT_FOUR_ARM_IDS,
    blocks: int = 1,
    restore_mode: str = "managed_runtime",
    local_subscription_only: bool = True,
    env: dict[str, str] | None = None,
    arm_driver: Callable[[dict[str, Any], dict[str, Any], dict[str, Any]], dict[str, Any]] | None = None,
    evidence_tier: str = "deterministic_smoke",
    min_active_compute_seconds: int | None = None,
    subscription_snapshot: dict[str, Any] | None = None,
    higher_is_better: bool | None = None,
) -> dict[str, Any]:
    """Verify checkpoint, enforce compute boundary, derive ABBA clones, run, and summarize."""
    driver, driver_kind, driver_name = _resolve_arm_driver(arm_driver)
    _validate_driver_evidence_tier(
        evidence_tier=evidence_tier,
        driver_kind=driver_kind,
        driver_name=driver_name,
    )
    compute_check = enforce_local_subscription_only(
        dict(os.environ if env is None else env),
        local_subscription_only=local_subscription_only,
    )
    subscription_selection = (
        select_highest_headroom_subscription(subscription_snapshot)
        if subscription_snapshot is not None
        else None
    )
    verified = verify_bench_ckpt(checkpoint_root, expected_sha256=expected_sha256)
    resolve_metric_direction(verified, higher_is_better=higher_is_better)
    if evidence_tier == "long_horizon_real_subscription":
        pm_elig = (
            (verified.get("manifest") or {}).get("point_metadata", {}).get("paired_eligibility")
            if isinstance(verified.get("manifest"), dict)
            else None
        )
        paired_eligible = verified.get("paired_eligible")
        if paired_eligible is None and isinstance(pm_elig, dict):
            paired_eligible = pm_elig.get("paired_eligible")
        if paired_eligible is False:
            reason = verified.get("paired_ineligible_reason") or (
                pm_elig.get("paired_ineligible_reason") if isinstance(pm_elig, dict) else None
            ) or "paired_ineligible"
            raise ValueError(
                f"checkpoint_paired_ineligible: cannot launch formal long_horizon_real_subscription ABBA ({reason})"
            )
    plan = build_abba_schedule(
        checkpoint_sha256=expected_sha256,
        arm_ids=arm_ids,
        blocks=blocks,
        restore_mode=restore_mode,
    )
    arm_bindings = {
        aid: CANONICAL_ABLATION_ARMS[aid].resolve_worker_runtime_binding()
        for aid in sorted({slot["arm_id"] for slot in plan["slots"]})
    }
    if evidence_tier == "long_horizon_real_subscription":
        unwired = {
            aid: binding["unwired_or_always_on_factors"]
            for aid, binding in arm_bindings.items()
            if binding["unwired_or_always_on_factors"]
        }
        if unwired:
            raise ValueError(
                "unwired_or_always_on_ablation_arm: cannot launch formal long_horizon_real_subscription "
                f"ABBA for arm(s) that would degrade to silent baseline no-ops: {unwired}"
            )
    output_dir = Path(output_dir).resolve()
    if output_dir.exists():
        raise ValueError(f"Ablation output directory already exists: {output_dir}")
    output_dir.mkdir(parents=True, mode=0o700)
    (output_dir / "ablation-plan.json").write_text(
        json.dumps(plan, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )

    slot_results: list[dict[str, Any]] = []
    for slot in plan["slots"]:
        clone_dir = output_dir / f"slot-{slot['slot_index']:02d}-{slot['arm_id']}-{slot['abba_position']}"
        clone_info = restore_bench_ckpt(
            checkpoint_root=checkpoint_root,
            expected_sha256=expected_sha256,
            destination=clone_dir,
            mode=slot["restore_mode"],
            clone_id=f"s{slot['slot_index']:02d}-{slot['abba_position'].lower()}-{slot['arm_id']}",
        )
        binding = arm_bindings[slot["arm_id"]]
        dispatched_slot = {
            **slot,
            "worker_env": dict(binding["worker_env"]),
            "machine_config_requirements": list(binding["machine_config_requirements"]),
        }
        with clone_exclusive_lock(clone_dir):
            run_result = driver(dispatched_slot, clone_info, verified)
        slot_results.append({
            "slot_index": slot["slot_index"],
            "pair_id": slot["pair_id"],
            "abba_position": slot["abba_position"],
            "arm_id": slot["arm_id"],
            "restore_mode": slot["restore_mode"],
            "clone_id": clone_info["clone_id"],
            "restored_score_verified": clone_info["score_exact_match"],
            "driver_kind": driver_kind,
            "driver_name": driver_name,
            **run_result,
        })

    summary = summarize_ablation_results(
        plan=plan,
        checkpoint_info=verified,
        slot_results=slot_results,
        evidence_tier=evidence_tier,
        driver_kind=driver_kind,
        driver_name=driver_name,
        min_active_compute_seconds=min_active_compute_seconds,
        higher_is_better=higher_is_better,
    )
    summary["compute_boundary_check"] = compute_check
    if subscription_selection is not None:
        summary["subscription_selection"] = subscription_selection
    (output_dir / "ablation-summary.json").write_text(
        json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    (output_dir / "ablation-summary.md").write_text(
        render_ablation_markdown(summary), encoding="utf-8"
    )
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_plan = sub.add_parser("plan", help="Generate a deterministic ABBA schedule JSON from one checkpoint_sha256")
    p_plan.add_argument("--checkpoint-sha256", required=True)
    p_plan.add_argument("--arm", action="append", dest="arms", default=None)
    p_plan.add_argument("--blocks", type=int, default=1)
    p_plan.add_argument("--restore-mode", choices=BENCH_CKPT_RESTORE_MODES, default="managed_runtime")

    p_smoke = sub.add_parser("smoke", help="Run a deterministic <15m ABBA multi-arm smoke ablation from a packed checkpoint")
    p_smoke.add_argument("--root", type=Path, required=True)
    p_smoke.add_argument("--expected-sha256", required=True)
    p_smoke.add_argument("--output", type=Path, required=True)
    p_smoke.add_argument("--arm", action="append", dest="arms", default=None)
    p_smoke.add_argument("--blocks", type=int, default=1)
    p_smoke.add_argument("--restore-mode", choices=BENCH_CKPT_RESTORE_MODES, default="managed_runtime")
    p_smoke.add_argument("--subscription-snapshot", type=Path, default=None)

    p_select = sub.add_parser("select-slot", help="Select the highest-headroom verified local Pro subscription slot from an allowance snapshot")
    p_select.add_argument("--snapshot", type=Path, required=True)
    p_select.add_argument("--max-age-seconds", type=float, default=120.0)

    args = parser.parse_args(argv)
    if args.command == "select-slot":
        snapshot_payload = json.loads(args.snapshot.resolve().read_text(encoding="utf-8"))
        out = select_highest_headroom_subscription(
            snapshot_payload,
            max_age_seconds=args.max_age_seconds,
        )
    elif args.command == "plan":
        arms = tuple(args.arms) if args.arms else DEFAULT_FOUR_ARM_IDS
        out = build_abba_schedule(
            checkpoint_sha256=args.checkpoint_sha256,
            arm_ids=arms,
            blocks=args.blocks,
            restore_mode=args.restore_mode,
        )
    else:
        arms = tuple(args.arms) if args.arms else DEFAULT_FOUR_ARM_IDS
        snapshot_payload = (
            json.loads(args.subscription_snapshot.resolve().read_text(encoding="utf-8"))
            if args.subscription_snapshot is not None
            else None
        )
        out = run_ckpt_ablation(
            checkpoint_root=args.root.resolve(),
            expected_sha256=args.expected_sha256,
            output_dir=args.output.resolve(),
            arm_ids=arms,
            blocks=args.blocks,
            restore_mode=args.restore_mode,
            local_subscription_only=True,
            evidence_tier="deterministic_smoke",
            subscription_snapshot=snapshot_payload,
        )
    print(json.dumps(out, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
