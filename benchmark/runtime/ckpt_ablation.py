"""ABBA multi-arm single-factor ablation runner from one verified bench checkpoint.

Derives isolated continuation clones from a single ``checkpoint_sha256``, maps
arm switches onto existing Workbench/Core contracts (preserving explicit ``off``),
enforces local-subscription-only compute boundaries and fault-only early stops,
and summarizes post-checkpoint trajectories with strict attribution boundaries.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
import re
import statistics
import time
from typing import Any, Callable
from uuid import uuid4

from benchmark.runtime.bench_ckpt import (
    BENCH_CKPT_RESTORE_MODES,
    clone_exclusive_lock,
    restore_bench_ckpt,
    verify_bench_ckpt,
)
from benchmark.runtime.active_clock_ledger import (
    DEFAULT_MAX_CONTROL_PLANE_OVERHEAD_RATIO as OVERHEAD_LIMIT,
    FORMAL_SLOT_MIN_ACTIVE_SECONDS,
    SUMMARY_SCHEMA_VERSION as CLOCK_SUMMARY_SCHEMA,
)
from benchmark.runtime.bench_ckpt_configs import (
    AUTHORIZED_COMPUTE_BOUNDARY, DEFAULT_FAULT_ONLY_STOP_POLICY, TARGET_BENCHMARK_PROFILES,
)
from benchmark.runtime.codex import CONTEXT_STRATEGY_MODES
from loopx.file_lock import write_bytes_atomic, write_json_atomic


CKPT_ABLATION_PLAN_SCHEMA = "ckpt_ablation_plan_v0"
CKPT_ABLATION_SUMMARY_SCHEMA = "ckpt_ablation_summary_v0"
CKPT_ABLATION_SLOT_SUMMARY_SCHEMA = "ckpt_ablation_slot_summary_v0"
TMP_QUARANTINE_RECORD_SCHEMA = "ckpt_ablation_tmp_quarantine_v0"

FOLD_MODES = ("off", "high_watermark")
SESSION_RETRIEVAL_MODES = ("off", "t_gated")
STRIDE_MODES = ("off", "evidence_conditioned_v1")
ATTRIBUTION_KINDS = ("baseline", "single_factor", "combined")
EVIDENCE_TIERS = ("deterministic_smoke", "long_horizon_real_subscription")
SCORE_DIRECTIONS = ("higher_is_better", "lower_is_better")
CONTROL_PLANE_COVERAGE_MODES = ("full_control_plane_cli", "wrapper_only", "unmeasured")
MIN_LONG_HORIZON_ACTIVE_SLOT_SECONDS = 5400
DEFAULT_LONG_HORIZON_ACTIVE_SLOT_SECONDS = 7200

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

    def worker_environment(self) -> dict[str, str]:
        """Only the worker consumes these overrides. No edits to the process environment."""
        from benchmark.runtime.codex import (
            LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV, LOOPX_BENCHMARK_SEMANTIC_UNIT_FOLD_ENV,
        )
        from loopx.capabilities.turn_execution_config import resolve_turn_execution_config_for_goal

        if self.attribution_kind != "baseline" and self.fold_high_watermark_ratio is None:
            raise ValueError(f"plan does not match worker capabilities, unwired_or_always_on_ablation_arm: {self.arm_id}")
        resolved = resolve_turn_execution_config_for_goal(
            cli_fold_mode=self.fold_mode, goal_policy={},
            cli_semantic_unit_fold=self.to_core_turn_execution_params().get("cli_semantic_unit_fold"),
        )
        if resolved["fold_mode"] != self.fold_mode:
            raise ValueError("Fold configuration differs from the planned arm")
        return {
            LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV: self.context_strategy_mode,
            LOOPX_BENCHMARK_SEMANTIC_UNIT_FOLD_ENV: json.dumps(resolved["semantic_unit_fold"] or {"enabled": False}),
        }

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
class SlotBudgetPolicy:
    """Validate the requested budget. The driver owns timekeeping and retries."""

    active_compute_seconds: int = DEFAULT_LONG_HORIZON_ACTIVE_SLOT_SECONDS
    exclude_quota_wait_from_budget: bool = True
    retry_on_quota_exhausted_without_consuming_turn: bool = True
    allow_short_slot_diagnostic: bool = False

    def __post_init__(self) -> None:
        if type(self.active_compute_seconds) is not int or self.active_compute_seconds <= 0:
            raise ValueError("active_compute_seconds must be a positive integer")
        if type(self.allow_short_slot_diagnostic) is not bool:
            raise ValueError("allow_short_slot_diagnostic must be a boolean")
        if self.exclude_quota_wait_from_budget is not True:
            raise ValueError(
                "SlotBudgetPolicy requires exclude_quota_wait_from_budget=True so quota pauses never shrink compute slots"
            )
        if self.retry_on_quota_exhausted_without_consuming_turn is not True:
            raise ValueError(
                "SlotBudgetPolicy requires retry_on_quota_exhausted_without_consuming_turn=True"
            )

    def validate_for_evidence_tier(self, evidence_tier: str) -> None:
        if evidence_tier not in EVIDENCE_TIERS:
            raise ValueError(f"evidence_tier must be one of {EVIDENCE_TIERS}")
        if (
            evidence_tier == "long_horizon_real_subscription"
            and not self.allow_short_slot_diagnostic
            and self.active_compute_seconds < MIN_LONG_HORIZON_ACTIVE_SLOT_SECONDS
        ):
            raise ValueError(
                "long_horizon_slot_budget_too_short: long_horizon_real_subscription requires "
                f"active_compute_seconds >= {MIN_LONG_HORIZON_ACTIVE_SLOT_SECONDS}s (90m; recommended 7200-10800s), "
                f"got {self.active_compute_seconds}s"
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "active_compute_seconds": self.active_compute_seconds,
            "exclude_quota_wait_from_budget": self.exclude_quota_wait_from_budget,
            "retry_on_quota_exhausted_without_consuming_turn": (
                self.retry_on_quota_exhausted_without_consuming_turn
            ),
            "allow_short_slot_diagnostic": self.allow_short_slot_diagnostic,
        }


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


def build_abba_schedule(
    *,
    checkpoint_sha256: str,
    arm_ids: list[str] | tuple[str, ...] = DEFAULT_FOUR_ARM_IDS,
    baseline_arm_id: str = "arm0_baseline",
    blocks: int = 1,
    reverse_order: bool = False,
    restore_mode: str = "managed_runtime",
    slot_budget: SlotBudgetPolicy | None = None,
    score_direction: str = "higher_is_better",
) -> dict[str, Any]:
    """Build a balanced ABBA execution schedule from one immutable checkpoint_sha256."""
    if restore_mode not in BENCH_CKPT_RESTORE_MODES:
        raise ValueError(f"restore_mode must be one of {BENCH_CKPT_RESTORE_MODES}")
    if type(reverse_order) is not bool:
        raise ValueError("reverse_order must be a boolean")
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
            # Keep A as the baseline for scoring even when treatment runs first.
            a1, a2 = ("A1", baseline_arm_id), ("A2", baseline_arm_id)
            b1, b2 = ("B1", treatment_id), ("B2", treatment_id)
            sequence = (b1, a1, a2, b2) if reverse_order else (a1, b1, b2, a2)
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
        **(
            {"slot_budget_policy": slot_budget.to_dict()}
            if slot_budget is not None
            else {}
        ),
        "slots": slots,
    }
    if score_direction not in SCORE_DIRECTIONS:
        raise ValueError(f"score_direction must be one of {SCORE_DIRECTIONS}")
    # Preserve existing plan digests for the original default direction.
    if score_direction != "higher_is_better":
        plan["score_direction"] = score_direction
    plan["plan_sha256"] = _plan_digest(plan)
    return plan


def _plan_digest(plan: dict[str, Any]) -> str:
    payload = {k: v for k, v in plan.items() if k != "plan_sha256"}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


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
    control_seconds = 0.0
    total_wall_seconds = 0.0
    peak_context = 42000
    cold_prefill = 0
    cached_in = 0
    uncached_in = 0
    out_tokens = 0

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
        control_seconds += time.monotonic() - ctrl_t0

        current_state["bonus"] = round(float(current_state.get("bonus", 0.0)) + delta_bonus, 4)
        current_state.setdefault("attempts", []).append(fp)
        candidate_file.write_text(json.dumps(current_state, indent=2) + "\n", encoding="utf-8")

        scored = _run_independent_scorer(scorer_argv, workspace=workspace, external_state=external_state)
        turn_wall = max(time.monotonic() - t0, 0.05)
        total_wall_seconds += turn_wall

        ctx = 42000 + turn_idx * (6000 if not has_fold else 2500)
        if has_fold and turn_idx == 2:
            cold_prefill += 12000
            ctx = 28000
        peak_context = max(peak_context, ctx)
        cached_in += int(ctx * (0.82 if not (has_fold and turn_idx == 2) else 0.35))
        uncached_in += int(ctx * (0.18 if not (has_fold and turn_idx == 2) else 0.65))
        out_tokens += 1800

        trajectory.append({
            "turn": turn_idx,
            "score": scored["score"],
            "score_delta_from_ckpt": round(scored["score"] - base_score, 6),
            "candidate_fingerprint": fp,
            "repeated_historical_dead_end": fp in dead_ends,
            "context_tokens": ctx,
        })

    return {
        "status": "completed",
        "stop_reason": "completed_budget",
        "effective_turns": turns,
        "trajectory": trajectory,
        "attempted_fingerprints": attempted_fingerprints,
        "final_score": trajectory[-1]["score"] if trajectory else base_score,
        "peak_score": (min if slot.get("score_direction") == "lower_is_better" else max)(
            (t["score"] for t in trajectory), default=base_score
        ),
        "control_plane_seconds": round(control_seconds, 6),
        "total_wall_seconds": round(total_wall_seconds, 6),
        "control_plane_coverage_mode": "wrapper_only",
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


def _score_improvement(score: float, base_score: float, score_direction: str) -> float:
    if score_direction == "lower_is_better":
        return float(base_score) - float(score)
    if score_direction == "higher_is_better":
        return float(score) - float(base_score)
    raise ValueError(f"score_direction must be one of {SCORE_DIRECTIONS}")


def _resolve_arm_coverage_mode(rows: list[dict[str, Any]]) -> str:
    modes: list[str] = [row.get("control_plane_coverage_mode", "wrapper_only") for row in rows]
    if any(mode not in CONTROL_PLANE_COVERAGE_MODES for mode in modes):
        raise ValueError(f"control_plane_coverage_mode must be one of {CONTROL_PLANE_COVERAGE_MODES}")
    # Use the weakest observation, including a legacy slot with no coverage label.
    return max(modes, key=CONTROL_PLANE_COVERAGE_MODES.index)


def _observed_total(
    rows: list[dict[str, Any]], field: str, *, seconds: bool = False, positive: bool = False,
) -> int | float | None:
    """Missing or invalid observations cannot contribute a zero to an arm total."""
    total: int | float = 0
    for row in rows:
        value = row.get(field)
        if type(value) is not int and not (seconds and type(value) is float):
            return None
        if not math.isfinite(value) or value < 0 or (positive and value == 0):
            return None
        total += value
    return total


def _active_seconds(rows: list[dict[str, Any]], coverage_mode: str) -> float | None:
    total = 0.0
    for row in rows:
        wall = _observed_total([row], "total_wall_seconds", seconds=True, positive=True)
        paused = _observed_total([row], "paused_quota_wait_seconds", seconds=True)
        if wall is None or (paused is None and "paused_quota_wait_seconds" in row):
            return None
        available = wall - (paused or 0)
        if "active_compute_seconds" in row:
            active = _observed_total([row], "active_compute_seconds", seconds=True, positive=True)
            if active is None or available <= 0 or active > available + 1e-6:
                return None
        elif paused is not None or coverage_mode == "wrapper_only":
            active = available
        else:
            return None
        if active <= 0:
            return None
        total += active
    return total


def _share(part: float | None, total: float | None) -> float | None:
    return part / total if part is not None and total else None


def _check_checkpoint(checkpoint: dict[str, Any], direction: str) -> None:
    metadata = checkpoint.get("manifest", {}).get("point_metadata", {})
    profile = TARGET_BENCHMARK_PROFILES.get(checkpoint.get("task_id"), {})
    extra = metadata.get("extra_metadata", {})
    for source in (
        checkpoint, metadata, profile, extra, metadata.get("score_receipt", {}),
        metadata.get("paired_eligibility", {}), extra.get("paired_eligibility", {}),
    ):
        if source.get("paired_eligible", True) is not True:
            raise ValueError("checkpoint_paired_ineligible")
        if (source.get("higher_is_better", direction == "higher_is_better") is not (direction == "higher_is_better")
                or any(source.get(key, direction) != direction for key in ("score_polarity", "metric_direction"))):
            raise ValueError("metric_direction_conflict")


def _fresh_fold_digest(receipt: Any, ratio: float) -> str | None:
    """Inspect applied driver evidence only. Never synthesize a fold from a preflight."""
    if not isinstance(receipt, dict) or (
        receipt.get("schema_version") != "loopx_semantic_unit_fold_swap_v0"
        or receipt.get("operator") != "FoldToReceipt" or receipt.get("status") != "committed"
        or receipt.get("trust_level") != "tool" or receipt.get("replayed", False) is not False
        or "reverted_before_turn_id" in receipt
    ):
        return None
    bounds = receipt.get("reclaim_bounds")
    if not isinstance(bounds, dict):
        return None
    turn = bounds.get("before_turn_id")
    if not isinstance(turn, str) or not turn or turn.strip() != turn or len(turn) > 256:
        return None
    occupied, window = bounds.get("context_tokens"), bounds.get("context_window")
    if (type(occupied) is not int or type(window) is not int
            or not 0 < occupied < 2**53 or not 0 < window < 2**53 or occupied / window < ratio):
        return None
    digest = receipt.get("receipt_sha256")
    hashes = (digest, bounds.get("native_session_sha256"), bounds.get("native_input_sha256"))
    return digest if all(isinstance(h, str) and re.fullmatch("[0-9a-f]{64}", h) for h in hashes) else None


def _verified_clock(row: dict[str, Any], target: int) -> bool:
    """Keep the clock summary separate from the resumable slot's own schema."""
    clock = row.get("active_clock")
    if not isinstance(clock, dict) or clock.get("schema_version") != CLOCK_SUMMARY_SCHEMA:
        return False
    if (clock.get("source") != "execution_intervals" or clock.get("min_active_compute_seconds") != target
            or clock.get("active_compute_verified") is not True or clock.get("active_budget_met") is not True
            or clock.get("retry_splitting_verified") is not True or clock.get("open_span_active") is not False
            or type(clock.get("unsplit_retry_count")) is not int or clock["unsplit_retry_count"] != 0):
        return False
    # The report and its clock must describe the same measured intervals.
    for key in ("active_compute_seconds", "control_plane_seconds", "excluded_wait_seconds",
                "excluded_pause_seconds", "excluded_retry_seconds", "excluded_judge_seconds",
                "unsplit_retry_count", "retry_splitting_verified", "active_compute_verified", "active_budget_met"):
        if key in row and (type(row[key]) is not type(clock.get(key)) or row[key] != clock[key]):
            return False
    excluded = [_observed_total([clock], key, seconds=True) for key in (
        "excluded_wait_seconds", "excluded_pause_seconds", "excluded_retry_seconds", "excluded_judge_seconds",
    )]
    if None in excluded or "control_plane_seconds" not in row:
        return False
    control = _observed_total([clock], "control_plane_seconds", seconds=True)
    if control is None:
        return False
    excluded_total = round(sum(v for v in excluded if v is not None), 6)
    accounted = round(row["active_compute_seconds"] + control + excluded_total, 6)
    return (accounted <= row["total_wall_seconds"] + 1e-6
            and row.get("paused_quota_wait_seconds", excluded[0]) == excluded[0]
            and clock.get("excluded_non_active_seconds") == excluded_total
            and clock.get("total_accounted_seconds") == accounted)


def _formal_exclusions(
    plan: dict[str, Any], rows: list[dict[str, Any]], checkpoint: dict[str, Any],
) -> list[str]:
    """Study eligibility only. Independent scoring and cost verification still apply."""
    policy = plan.get("slot_budget_policy", {})
    target = policy.get("active_compute_seconds")
    if type(target) is not int or target < FORMAL_SLOT_MIN_ACTIVE_SECONDS or policy.get("allow_short_slot_diagnostic"):
        return ["diagnostic_budget"]
    if (checkpoint.get("checkpoint_sha256") != plan["checkpoint_sha256"]
            or not re.fullmatch("[0-9a-f]{64}", str(plan["checkpoint_sha256"]))):
        return ["checkpoint_mismatch"]
    if plan["plan_sha256"] != _plan_digest(plan):
        return ["plan_mismatch"]
    if policy != SlotBudgetPolicy(active_compute_seconds=target).to_dict():
        return ["invalid_budget_policy"]
    if any(type(row.get("slot_index")) is not int or row.get("restore_mode") != plan["restore_mode"] for row in rows):
        return ["invalid_slot_identity"]
    reasons: set[str] = set()
    seen: set[str] = set()
    for row in rows:
        if any(type(row.get(k)) not in (int, float) or not math.isfinite(row[k]) for k in ("peak_score", "final_score")):
            reasons.add("invalid_score")
        if (row.get("status") not in ("completed", "finished") or row.get("restored_score_verified") is not True
                or any(row.get(key) != plan[key] for key in ("checkpoint_sha256", "plan_sha256"))
                or row.get("driver_kind") != "local_subscription_driver"
                or row.get("provider") not in AUTHORIZED_COMPUTE_BOUNDARY["allowed_providers"]
                or any(not isinstance(row.get(k), str) or not row[k].strip() or row[k] != rows[0].get(k)
                       for k in ("provider", "model", "effort", "driver_name"))):
            reasons.add("unmatched_execution")
        if not _verified_clock(row, target):
            reasons.add("unverified_active_time")
        # A cheap slot must not hide another slot exceeding a limit.
        for part, total in (("control_plane_seconds", "active_compute_seconds"),
                            ("control_plane_tool_steps", "total_tool_steps"),
                            ("control_plane_token_steps", "cumulative_token_steps")):
            ratio = _share(_observed_total([row], part, seconds=part.endswith("_seconds")),
                           _observed_total([row], total, seconds=total.endswith("_seconds"), positive=True))
            if ratio is None or ratio >= OVERHEAD_LIMIT:
                reasons.add("unverified_slot_overhead")
        receipts = row.get("fold_receipts")
        arm = CANONICAL_ABLATION_ARMS[row["arm_id"]]
        if arm.attribution_kind == "baseline":
            if receipts != []:
                reasons.add("unverified_baseline")
        elif arm.fold_high_watermark_ratio is None or arm.attribution_kind != "single_factor":
            reasons.add("unverified_treatment")
        elif not isinstance(receipts, list) or not receipts:
            reasons.add("missing_fold_receipt")
        else:
            for receipt in receipts:
                digest = _fresh_fold_digest(receipt, arm.fold_high_watermark_ratio)
                if not digest or digest in seen:
                    reasons.add("invalid_or_reused_fold")
                else:
                    seen.add(digest)
    return sorted(reasons)


def summarize_ablation_results(
    *,
    plan: dict[str, Any],
    checkpoint_info: dict[str, Any],
    slot_results: list[dict[str, Any]],
    evidence_tier: str = "deterministic_smoke",
    driver_kind: str | None = None,
    driver_name: str | None = None,
    cache_read_discount: float = 0.1,
    score_direction: str = "higher_is_better",
) -> dict[str, Any]:
    """Aggregate per-arm and ABBA-paired post-checkpoint metrics and 3D overhead checks."""
    if evidence_tier not in EVIDENCE_TIERS:
        raise ValueError(f"evidence_tier must be one of {EVIDENCE_TIERS}")
    if score_direction not in SCORE_DIRECTIONS:
        raise ValueError(f"score_direction must be one of {SCORE_DIRECTIONS}")
    if plan.get("score_direction", score_direction) != score_direction:
        raise ValueError("score_direction conflicts with the ablation plan")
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
    if evidence_tier == "long_horizon_real_subscription":
        _check_checkpoint(checkpoint_info, score_direction)
    base_score = float(checkpoint_info["score"])
    dead_ends = set(checkpoint_info.get("dead_end_fingerprints", []))

    by_arm: dict[str, list[dict[str, Any]]] = {}
    for entry in slot_results:
        by_arm.setdefault(entry["arm_id"], []).append(entry)

    arm_summaries: dict[str, dict[str, Any]] = {}
    for arm_id, rows in sorted(by_arm.items()):
        contract = CANONICAL_ABLATION_ARMS[arm_id]
        net_deltas = [
            _score_improvement(float(r["peak_score"]), base_score, score_direction)
            for r in rows
        ]
        final_deltas = [
            _score_improvement(float(r["final_score"]), base_score, score_direction)
            for r in rows
        ]
        total_attempts = sum(len(r.get("attempted_fingerprints", [])) for r in rows)
        repeated_attempts = sum(
            sum(1 for fp in r.get("attempted_fingerprints", []) if fp in dead_ends)
            for r in rows
        )
        coverage_mode = _resolve_arm_coverage_mode(rows)
        if evidence_tier == "deterministic_smoke" and coverage_mode == "full_control_plane_cli":
            coverage_mode = "wrapper_only"
        ctrl_sec = _observed_total(rows, "control_plane_seconds", seconds=True)
        wall_sec = _observed_total(rows, "total_wall_seconds", seconds=True)
        paused_sec = _observed_total(rows, "paused_quota_wait_seconds", seconds=True)
        active_sec = _active_seconds(rows, coverage_mode)
        overhead_ratio = _share(ctrl_sec, active_sec) if coverage_mode != "unmeasured" else None

        cached_in = sum(int(r.get("cached_input_tokens", 0)) for r in rows)
        uncached_in = sum(int(r.get("uncached_input_tokens", 0)) for r in rows)
        out_tok = sum(int(r.get("output_tokens", 0)) for r in rows)
        cold_prefill = sum(int(r.get("cold_prefill_tokens", 0)) for r in rows)
        cache_aware_input = round(uncached_in + cache_read_discount * cached_in, 2)
        cached = _observed_total(rows, "cached_input_tokens")
        uncached = _observed_total(rows, "uncached_input_tokens")
        total_input = cached + uncached if cached is not None and uncached is not None else None

        total_tool_steps = _observed_total(rows, "total_tool_steps", positive=True)
        cp_tool_steps = _observed_total(rows, "control_plane_tool_steps")
        wasted_tool_steps = _observed_total(rows, "wasted_tool_steps")
        total_positive_gain = sum(max(0.0, d) for d in net_deltas)
        cumulative_token_steps = _observed_total(rows, "cumulative_token_steps", positive=True)
        usage_steps_total = _observed_total(rows, "usage_steps_done")
        cp_token_steps = _observed_total(rows, "control_plane_token_steps")
        oversized_tokens = _observed_total(rows, "oversized_tool_output_tokens")
        oversized_token_steps = _observed_total(rows, "oversized_tool_output_token_steps")

        full = coverage_mode == "full_control_plane_cli"
        cp_tool_ratio = _share(cp_tool_steps, total_tool_steps) if full else None
        cp_token_steps_share = _share(cp_token_steps, cumulative_token_steps) if full else None
        ratios = {
            "wall_clock_control_plane_tax": overhead_ratio,
            "loopx_cli_tool_step_tax": cp_tool_ratio,
            "loopx_cli_context_token_steps_tax": cp_token_steps_share,
        }
        unmeasured_boundaries = [key for key, value in ratios.items() if value is None]
        if coverage_mode == "unmeasured":
            three_dim_status = "unmeasured"
        elif any(value >= OVERHEAD_LIMIT for value in ratios.values() if value is not None):
            three_dim_status = "fail"
        elif not full:
            three_dim_status = "partial_wrapper_only"
        elif unmeasured_boundaries:
            three_dim_status = "incomplete_full_cli_metrics"
        else:
            three_dim_status = "pass"

        billing_values = {r.get("billing_usd", "unknown") for r in rows}
        billing_usd: Any = "unknown"
        if evidence_tier == "deterministic_smoke" and all(
            type(v) in (int, float) and math.isfinite(v) and v >= 0 for v in billing_values
        ) and billing_values:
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
            "score_direction": score_direction,
            "mean_peak_post_ckpt_delta": round(statistics.fmean(net_deltas), 6) if net_deltas else 0.0,
            "mean_final_post_ckpt_delta": round(statistics.fmean(final_deltas), 6) if final_deltas else 0.0,
            "dead_end_attempts": repeated_attempts,
            "total_post_ckpt_attempts": total_attempts,
            "dead_end_repeat_rate": round(repeated_attempts / total_attempts, 6) if total_attempts else 0.0,
            "control_plane_seconds": ctrl_sec,
            "total_wall_seconds": wall_sec,
            "active_compute_seconds": active_sec,
            "paused_quota_wait_seconds": paused_sec,
            "quota_pause_count": _observed_total(rows, "quota_pause_count"),
            "control_plane_overhead_ratio": overhead_ratio,
            "control_plane_under_5pct": overhead_ratio is not None and overhead_ratio < OVERHEAD_LIMIT,
            "control_plane_coverage_mode": coverage_mode,
            "three_dim_overhead_status": three_dim_status,
            "three_dim_overhead_under_5pct": three_dim_status == "pass",
            "unmeasured_control_plane_boundaries": unmeasured_boundaries,
            "tool_call_efficiency": {
                "total_tool_steps": total_tool_steps,
                "control_plane_tool_steps": cp_tool_steps,
                "control_plane_tool_step_ratio": cp_tool_ratio,
                "control_plane_tool_step_under_5pct": cp_tool_ratio < OVERHEAD_LIMIT if cp_tool_ratio is not None else None,
                "wasted_tool_steps": wasted_tool_steps,
                "wasted_tool_step_rate": _share(wasted_tool_steps, total_tool_steps),
                "tool_steps_per_score_gain": _share(total_tool_steps, total_positive_gain),
            },
            "context_occupancy_efficiency": {
                "cumulative_token_steps": cumulative_token_steps,
                "usage_steps_total": usage_steps_total,
                "mean_step_context_tokens": _share(cumulative_token_steps, usage_steps_total),
                "control_plane_context_tokens": _observed_total(rows, "control_plane_context_tokens"),
                "control_plane_token_steps": cp_token_steps,
                "control_plane_token_steps_share": cp_token_steps_share,
                "control_plane_context_under_5pct": cp_token_steps_share < OVERHEAD_LIMIT if cp_token_steps_share is not None else None,
                "oversized_tool_output_count": _observed_total(rows, "oversized_tool_output_count"),
                "oversized_tool_output_tokens": oversized_tokens,
                "oversized_tool_output_share": _share(oversized_tokens, _observed_total(rows, "total_tool_output_tokens")),
                "oversized_tool_output_token_steps": oversized_token_steps,
                "oversized_tool_output_token_steps_share": _share(oversized_token_steps, cumulative_token_steps),
            },
            "cache_and_prefill_efficiency": {
                "cold_prefill_tokens": cold_prefill,
                "cold_prefill_ratio": _share(_observed_total(rows, "cold_prefill_tokens"), uncached),
                "cache_hit_rate": _share(cached, total_input),
                "cache_cliff_count": _observed_total(rows, "cache_cliff_count"),
            },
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

    # ABBA paired comparisons per pair_id (mean(B1, B2) - mean(A1, A2)) in improvement direction
    expected: dict[str, set[tuple[int, str, str]]] = {}
    for slot in plan["slots"]:
        expected.setdefault(slot["pair_id"], set()).add(
            (slot["slot_index"], slot["abba_position"], slot["arm_id"])
        )

    def meets_budget(row: dict[str, Any]) -> bool:
        if evidence_tier != "long_horizon_real_subscription":
            return True
        # Wall minus quota pauses may still include scoring and retries.
        target = plan.get("slot_budget_policy", {}).get("active_compute_seconds")
        return _slot_meets_active_target(row, target) if target is not None else False

    pairs_by_id: dict[str, list[dict[str, Any]]] = {}
    for entry in slot_results:
        pairs_by_id.setdefault(entry["pair_id"], []).append(entry)

    abba_pairs: list[dict[str, Any]] = []
    counterexamples: list[dict[str, Any]] = []
    for pair_id, rows in sorted(pairs_by_id.items()):
        observed = {(r["slot_index"], r["abba_position"], r["arm_id"]) for r in rows}
        if len(observed) != len(rows) or observed != expected.get(pair_id) or not all(map(meets_budget, rows)):
            continue
        a_rows = [r for r in rows if r["abba_position"] in {"A1", "A2"}]
        b_rows = [r for r in rows if r["abba_position"] in {"B1", "B2"}]
        if sorted(row["abba_position"] for row in rows) != ["A1", "A2", "B1", "B2"]:
            continue
        treatment_id = b_rows[0]["arm_id"]
        a_delta = statistics.fmean(
            _score_improvement(float(r["peak_score"]), base_score, score_direction) for r in a_rows
        )
        b_delta = statistics.fmean(
            _score_improvement(float(r["peak_score"]), base_score, score_direction) for r in b_rows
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
        pair_record = {
            "pair_id": pair_id,
            "treatment_arm_id": treatment_id,
            "attribution_kind": CANONICAL_ABLATION_ARMS[treatment_id].attribution_kind,
            "score_direction": score_direction,
            "baseline_mean_delta": round(a_delta, 6),
            "treatment_mean_delta": round(b_delta, 6),
            "abba_paired_net_gain": paired_gain,
            "baseline_dead_end_repeat_rate": round(a_repeat, 6),
            "treatment_dead_end_repeat_rate": round(b_repeat, 6),
            "dead_end_repeat_rate_reduction": round(a_repeat - b_repeat, 6),
        }
        abba_pairs.append(pair_record)
        if paired_gain <= 0:
            counterexamples.append({
                "pair_id": pair_id,
                "treatment_arm_id": treatment_id,
                "abba_paired_net_gain": paired_gain,
                "note": "non_positive_post_ckpt_gain_retained",
            })

    complete = (
        bool(abba_pairs)
        and len(abba_pairs) == len(expected)
        and len(slot_results) == len(plan["slots"])
    )
    all_under_5pct = complete and all(item["control_plane_under_5pct"] for item in arm_summaries.values())
    all_three_dim_verified = complete and all(
        item["three_dim_overhead_under_5pct"] for item in arm_summaries.values()
    )
    exclusions: list[str] = []
    if evidence_tier != "long_horizon_real_subscription":
        exclusions.append("diagnostic_only")
    elif not complete:
        exclusions.append("incomplete_schedule")
    else:
        exclusions = _formal_exclusions(plan, slot_results, checkpoint_info)
        if plan.get("score_direction", "higher_is_better") != score_direction:
            exclusions.append("unbound_score_direction")
        if not all_three_dim_verified:
            exclusions.append("unverified_arm_overhead")
    return {
        "all_pairs_formal_eligible": not exclusions,
        "formal_exclusions": exclusions,
        "schema_version": CKPT_ABLATION_SUMMARY_SCHEMA,
        "evidence_tier": evidence_tier,
        "driver_kind": effective_driver_kind,
        "driver_name": effective_driver_name,
        "checkpoint_sha256": plan["checkpoint_sha256"],
        "plan_sha256": plan["plan_sha256"],
        "task_id": checkpoint_info["task_id"],
        "stage": checkpoint_info["stage"],
        "checkpoint_score": base_score,
        "score_direction": score_direction,
        "schedule_complete": complete,
        "all_arms_control_plane_under_5pct": all_under_5pct,
        "all_arms_three_dim_control_plane_verified": all_three_dim_verified,
        "arms": arm_summaries,
        "abba_pairs": abba_pairs,
        "counterexamples": counterexamples,
        "slots": slot_results,
    }


def render_ablation_markdown(summary: dict[str, Any]) -> str:
    def percent(value: float | None) -> str:
        return f"{value:.2%}" if value is not None else "n/a"

    lines = [
        f"# Checkpoint ABBA Ablation Summary (`{summary['task_id']}` / `{summary['stage']}`)",
        "",
        f"- **Evidence Tier**: `{summary['evidence_tier']}`",
        f"- **Driver**: `{summary.get('driver_name', 'unknown')}` (`{summary.get('driver_kind', 'unknown')}`)",
        f"- **Checkpoint SHA-256**: `{summary['checkpoint_sha256']}`",
        f"- **Checkpoint Score**: `{summary['checkpoint_score']}` (`{summary.get('score_direction', 'higher_is_better')}`)",
        f"- **Schedule complete**: `{summary.get('schedule_complete', False)}`",
        f"- **Formal ABBA eligible**: `{summary.get('all_pairs_formal_eligible', False)}`",
        f"- **Exclusions**: {', '.join(summary.get('formal_exclusions', [])) or 'none'}",
        f"- **Active Time Control-Plane < 5%**: `{summary['all_arms_control_plane_under_5pct']}`",
        f"- **Full 3D Control-Plane Overhead Verified (< 5% on Active Time + Tool-Steps + Token-Steps)**: `{summary.get('all_arms_three_dim_control_plane_verified', False)}`",
        "",
        "| Arm | Attribution | Peak Gain | Dead-End Repeat | Coverage | 3D <5% Status | Active Time Ctrl | CP Tools | CP Token-Steps | Oversized Out TS | Cold Prefill/Uncached | Peak Ctx | Billing USD |",
        "|---|---|---:|---:|---|---|---:|---:|---:|---:|---:|---:|---|",
    ]
    for arm in summary["arms"].values():
        tce = arm.get("tool_call_efficiency", {})
        coe = arm.get("context_occupancy_efficiency", {})
        cpe = arm.get("cache_and_prefill_efficiency", {})
        cp_tool_str = percent(tce.get("control_plane_tool_step_ratio"))
        cp_ts_str = percent(coe.get("control_plane_token_steps_share"))
        ov_ts_str = percent(coe.get("oversized_tool_output_token_steps_share"))
        cp_ratio_str = percent(cpe.get("cold_prefill_ratio"))
        lines.append(
            f"| `{arm['arm_id']}` | `{arm['attribution_kind']}` | {arm['mean_peak_post_ckpt_delta']:+.4f} | "
            f"{arm['dead_end_repeat_rate']:.1%} | `{arm.get('control_plane_coverage_mode', 'wrapper_only')}` | "
            f"`{arm.get('three_dim_overhead_status', 'partial_wrapper_only')}` | "
            f"{percent(arm['control_plane_overhead_ratio'])} | {cp_tool_str} | {cp_ts_str} | {ov_ts_str} | "
            f"{cp_ratio_str} | {arm['peak_context_tokens']} | `{arm['billing_usd']}` |"
        )
    lines.extend(["", "## ABBA Paired Deltas vs Baseline", ""])
    for pair in summary["abba_pairs"]:
        lines.append(
            f"- `{pair['pair_id']}` (`{pair['attribution_kind']}`): "
            f"net_gain=`{pair['abba_paired_net_gain']:+.4f}`, "
            f"dead_end_repeat_reduction=`{pair['dead_end_repeat_rate_reduction']:+.1%}`"
        )
    return "\n".join(lines) + "\n"


def quarantine_shared_tmp_paths(
    watched_paths: list[Path] | tuple[Path, ...],
    *,
    quarantine_dir: Path | None = None,
    audit_log_path: Path | None = None,
    slot_id: str = "shared",
) -> dict[str, Any]:
    """Fail on shared entries unless the caller requests same-filesystem quarantine."""
    watched = [Path(p) for p in watched_paths]
    present = [p for p in watched if p.exists() or p.is_symlink()]
    if not present:
        return {"clean": True, "quarantined_count": 0, "quarantined_entries": []}
    if quarantine_dir is None:
        names = [p.name for p in present]
        raise RuntimeError(f"Contamination sentinel failed: stale shared tmp entries present: {names}")

    qdir = Path(quarantine_dir).resolve()
    qdir.mkdir(parents=True, exist_ok=True)
    quarantined_entries: list[dict[str, Any]] = []
    if not slot_id or any(not (ch.isalnum() or ch in "-_.") for ch in slot_id):
        raise ValueError("Invalid quarantine slot_id")
    for src in present:
        dest = qdir / f"{slot_id}-{uuid4().hex}"
        try:
            os.replace(src, dest)
        except FileNotFoundError:
            # A sibling may have moved this sentinel. Recheck all paths below.
            continue
        record = {
            "schema_version": TMP_QUARANTINE_RECORD_SCHEMA,
            "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "slot_id": slot_id,
            "entry_name": src.name,
            "quarantined_name": dest.name,
            "action": "quarantined",
        }
        quarantined_entries.append(record)
        if audit_log_path is not None:
            audit_path = Path(audit_log_path)
            audit_path.parent.mkdir(parents=True, exist_ok=True)
            with audit_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(record, sort_keys=True) + "\n")

    remaining = [p.name for p in watched if p.exists() or p.is_symlink()]
    if remaining:
        raise RuntimeError(
            f"Contamination sentinel failed after quarantine: remaining shared tmp entries: {remaining}"
        )
    return {
        "clean": True,
        "quarantined_count": len(quarantined_entries),
        "quarantined_entries": quarantined_entries,
    }


def _slot_meets_active_target(row: dict[str, Any], target: int | None) -> bool:
    """Never infer active time from wall time or rounded display hours."""
    if any(row.get(key, True) is not True for key in (
        "active_target_met", "active_compute_verified", "retry_splitting_verified", "active_budget_met",
    )):
        return False
    if target is None:
        return True
    if type(target) is not int or target <= 0 or "active_compute_seconds" not in row:
        return False
    active = _active_seconds([row], "full_control_plane_cli")
    return active is not None and active >= target


def _read_finished_slot(
    directory: Path, identity: dict[str, Any], target: int | None,
) -> dict[str, Any]:
    path = directory / "slot-summary.json"
    if directory.is_symlink() or path.is_symlink() or not path.is_file():
        raise ValueError("Cannot resume an incomplete clone; preserve it for driver recovery")
    with clone_exclusive_lock(directory):
        saved = json.loads(path.read_text(encoding="utf-8"))
        binding = directory / "clone-binding.json"
        if binding.is_symlink() or not binding.is_file():
            raise ValueError("Cannot resume without the original clone binding")
        bound = json.loads(binding.read_text(encoding="utf-8"))
        if not isinstance(bound, dict) or (
            bound.get("clone_id"), bound.get("source_checkpoint_sha256"), bound.get("mode")
        ) != (identity["clone_id"], identity["checkpoint_sha256"], identity["restore_mode"]):
            raise ValueError("Cannot resume a different restored clone")
    if not isinstance(saved, dict) or any(
        type(saved.get(key)) is not type(value) or saved[key] != value
        for key, value in identity.items()
    ):
        raise ValueError("Cannot resume a slot with mismatched identity or restoration evidence")
    for key in ("peak_score", "final_score"):
        if type(saved.get(key)) not in (int, float) or not math.isfinite(saved[key]):
            raise ValueError(f"Cannot reuse a slot without a finite {key}")
    if not _slot_meets_active_target(saved, target):
        raise ValueError("Cannot reuse a short or unmeasured slot; preserve it for driver recovery")
    return saved


def run_ckpt_ablation(
    *,
    checkpoint_root: Path,
    expected_sha256: str,
    output_dir: Path,
    arm_ids: list[str] | tuple[str, ...] = DEFAULT_FOUR_ARM_IDS,
    blocks: int = 1,
    reverse_order: bool = False,
    restore_mode: str = "managed_runtime",
    local_subscription_only: bool = True,
    env: dict[str, str] | None = None,
    arm_driver: Callable[[dict[str, Any], dict[str, Any], dict[str, Any]], dict[str, Any]] | None = None,
    evidence_tier: str = "deterministic_smoke",
    score_direction: str = "higher_is_better",
    slot_budget: SlotBudgetPolicy | None = None,
    resume: bool = False,
    min_active_hours_per_slot: float | None = None,
    watched_tmp_paths: list[Path] | tuple[Path, ...] | None = None,
    tmp_quarantine_dir: Path | None = None,
) -> dict[str, Any]:
    """Verify checkpoint, enforce compute boundary, derive ABBA clones, run, and summarize."""
    if type(resume) is not bool:
        raise ValueError("resume must be a boolean")
    if min_active_hours_per_slot is not None and (
        not isinstance(min_active_hours_per_slot, (int, float))
        or isinstance(min_active_hours_per_slot, bool)
        or not math.isfinite(float(min_active_hours_per_slot))
        or float(min_active_hours_per_slot) <= 0.0
    ):
        raise ValueError("min_active_hours_per_slot must be a finite positive number when provided")
    driver, driver_kind, driver_name = _resolve_arm_driver(arm_driver)
    _validate_driver_evidence_tier(
        evidence_tier=evidence_tier,
        driver_kind=driver_kind,
        driver_name=driver_name,
    )
    if min_active_hours_per_slot is not None:
        minimum = math.ceil(min_active_hours_per_slot * 3600)
        if slot_budget is None:
            slot_budget = SlotBudgetPolicy(active_compute_seconds=minimum)
        elif slot_budget.active_compute_seconds < minimum:
            raise ValueError("slot budget is below min_active_hours_per_slot")
    if slot_budget is None and evidence_tier == "long_horizon_real_subscription":
        slot_budget = SlotBudgetPolicy()
    if slot_budget is not None:
        slot_budget.validate_for_evidence_tier(evidence_tier)
    compute_check = enforce_local_subscription_only(
        dict(os.environ if env is None else env),
        local_subscription_only=local_subscription_only,
    )
    verified = verify_bench_ckpt(checkpoint_root, expected_sha256=expected_sha256)
    plan = build_abba_schedule(
        checkpoint_sha256=expected_sha256,
        arm_ids=arm_ids,
        blocks=blocks,
        reverse_order=reverse_order,
        restore_mode=restore_mode,
        slot_budget=slot_budget,
        score_direction=score_direction,
    )
    output_dir = Path(output_dir).resolve()
    target = slot_budget.active_compute_seconds if slot_budget is not None else None
    plan_path = output_dir / "ablation-plan.json"
    existing = output_dir.exists()
    if existing and not resume:
        raise ValueError(f"Ablation output directory already exists: {output_dir}")
    if existing and (not plan_path.is_file() or plan_path.is_symlink()):
        raise ValueError("Cannot resume without the original ablation-plan.json")
    environments = {}
    if evidence_tier == "long_horizon_real_subscription":
        _check_checkpoint(verified, score_direction)
        if target is not None and target >= FORMAL_SLOT_MIN_ACTIVE_SECONDS:
            for aid in {slot["arm_id"] for slot in plan["slots"]}:
                environments[aid] = CANONICAL_ABLATION_ARMS[aid].worker_environment()
    if not existing:
        output_dir.mkdir(parents=True, mode=0o700)

    with clone_exclusive_lock(output_dir):
        if existing:
            prior = json.loads(plan_path.read_text(encoding="utf-8"))
            if json.dumps(prior, sort_keys=True) != json.dumps(plan, sort_keys=True):
                raise ValueError("Cannot resume: existing ablation-plan.json does not match requested plan")
        else:
            write_json_atomic(plan_path, plan, sort_keys=True)

        audit_log_path = output_dir / "tmp-quarantine.jsonl" if tmp_quarantine_dir is not None else None
        quarantine_events_total = 0
        resumed = 0
        prepared = []
        # Check every existing slot before a single new driver call, even after a gap.
        for slot in plan["slots"]:
            index = slot["slot_index"]
            position = slot["abba_position"]
            arm = slot["arm_id"]
            clone_dir = output_dir / f"slot-{index:02d}-{arm}-{position}"
            identity = {
                "schema_version": CKPT_ABLATION_SLOT_SUMMARY_SCHEMA,
                "status": "finished",
                "checkpoint_sha256": expected_sha256,
                "plan_sha256": plan["plan_sha256"],
                "evidence_tier": evidence_tier,
                "slot_index": index,
                "pair_id": slot["pair_id"],
                "abba_position": position,
                "arm_id": arm,
                "restore_mode": slot["restore_mode"],
                "clone_id": f"s{index:02d}-{position.lower()}-{arm}",
                "restored_score_verified": True,
                "driver_kind": driver_kind,
                "driver_name": driver_name,
            }
            cached = None
            if clone_dir.exists() or clone_dir.is_symlink():
                cached = _read_finished_slot(clone_dir, identity, target)
                resumed += 1
            prepared.append((slot, clone_dir, identity, cached))

        slot_results: list[dict[str, Any]] = []
        for slot, clone_dir, identity, cached in prepared:
            if cached is not None:
                slot_results.append(cached)
                continue
            if watched_tmp_paths:
                qres = quarantine_shared_tmp_paths(
                    watched_tmp_paths,
                    quarantine_dir=tmp_quarantine_dir,
                    audit_log_path=audit_log_path,
                    slot_id=clone_dir.name,
                )
                quarantine_events_total += int(qres["quarantined_count"])

            clone_info = restore_bench_ckpt(
                checkpoint_root=checkpoint_root,
                expected_sha256=expected_sha256,
                destination=clone_dir,
                mode=slot["restore_mode"],
                clone_id=identity["clone_id"],
            )
            if clone_info["score_exact_match"] is not True or clone_info["clone_id"] != identity["clone_id"]:
                raise ValueError("Restoration did not match the scheduled clone")
            with clone_exclusive_lock(clone_dir):
                driver_slot = dict(slot, score_direction=score_direction)
                if slot_budget is not None:
                    driver_slot["slot_budget_policy"] = slot_budget.to_dict()
                if environments:
                    driver_slot["worker_env"] = dict(environments[slot["arm_id"]])
                run_result = driver(driver_slot, clone_info, verified)
                if run_result.get("status") == "completed":
                    run_result = dict(run_result, status="finished")
                if any(
                    type(run_result[k]) is not type(identity[k]) or run_result[k] != identity[k]
                    for k in identity.keys() & run_result.keys()
                ):
                    raise ValueError("Driver cannot replace scheduled slot identity")
                slot_record = {**run_result, **identity}
                if target is not None:
                    slot_record["active_target_hours"] = target / 3600
                    slot_record["active_target_met"] = _slot_meets_active_target(slot_record, target)
                write_json_atomic(clone_dir / "slot-summary.json", slot_record, sort_keys=True)
                slot_results.append(slot_record)

        summary = summarize_ablation_results(
            plan=plan,
            checkpoint_info=verified,
            slot_results=slot_results,
            evidence_tier=evidence_tier,
            driver_kind=driver_kind,
            driver_name=driver_name,
            score_direction=score_direction,
        )
        summary["compute_boundary_check"] = compute_check
        summary["resume_used"] = resume
        summary["resumed_slot_count"] = resumed
        summary["tmp_quarantine_events_count"] = quarantine_events_total
        if min_active_hours_per_slot is not None:
            summary["min_active_hours_per_slot"] = float(min_active_hours_per_slot)
            summary["all_slots_active_target_met"] = all(
                _slot_meets_active_target(s, target) for s in slot_results
            )
        write_json_atomic(output_dir / "ablation-summary.json", summary, sort_keys=True)
        write_bytes_atomic(output_dir / "ablation-summary.md", render_ablation_markdown(summary).encode())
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
    p_smoke.add_argument("--resume", action="store_true", help="Reuse verified finished slots, preserving incomplete clones for driver recovery")
    p_smoke.add_argument("--min-active-hours-per-slot", type=float, default=None)

    for command in (p_plan, p_smoke):
        command.add_argument(
            "--reverse-order", action="store_true",
            help="Run BAAB for each pair, keeping A as baseline and B as treatment",
        )
    args = parser.parse_args(argv)
    arms = tuple(args.arms) if args.arms else DEFAULT_FOUR_ARM_IDS
    if args.command == "plan":
        out = build_abba_schedule(
            checkpoint_sha256=args.checkpoint_sha256,
            arm_ids=arms,
            blocks=args.blocks,
            reverse_order=args.reverse_order,
            restore_mode=args.restore_mode,
        )
    else:
        out = run_ckpt_ablation(
            checkpoint_root=args.root.resolve(),
            expected_sha256=args.expected_sha256,
            output_dir=args.output.resolve(),
            arm_ids=arms,
            blocks=args.blocks,
            reverse_order=args.reverse_order,
            restore_mode=args.restore_mode,
            local_subscription_only=True,
            evidence_tier="deterministic_smoke",
            resume=bool(args.resume),
            min_active_hours_per_slot=args.min_active_hours_per_slot,
        )
    print(json.dumps(out, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
