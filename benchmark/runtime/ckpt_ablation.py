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
import shutil
import statistics
import time
from typing import Any, Callable

from benchmark.runtime.bench_ckpt import (
    BENCH_CKPT_RESTORE_MODES,
    clone_exclusive_lock,
    restore_bench_ckpt,
    verify_bench_ckpt,
)
from benchmark.runtime.bench_ckpt_configs import DEFAULT_FAULT_ONLY_STOP_POLICY
from benchmark.runtime.codex import CONTEXT_STRATEGY_MODES


CKPT_ABLATION_PLAN_SCHEMA = "ckpt_ablation_plan_v0"
CKPT_ABLATION_SUMMARY_SCHEMA = "ckpt_ablation_summary_v0"
CKPT_ABLATION_SLOT_SUMMARY_SCHEMA = "ckpt_ablation_slot_summary_v0"
TMP_QUARANTINE_RECORD_SCHEMA = "ckpt_ablation_tmp_quarantine_v0"

FOLD_MODES = ("off", "high_watermark")
SESSION_RETRIEVAL_MODES = ("off", "t_gated")
STRIDE_MODES = ("off", "evidence_conditioned_v1")
ATTRIBUTION_KINDS = ("baseline", "single_factor", "combined")
EVIDENCE_TIERS = ("deterministic_smoke", "long_horizon_real_subscription")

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
    current_state = (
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
        "peak_score": max((t["score"] for t in trajectory), default=base_score),
        "control_plane_seconds": round(control_seconds, 6),
        "total_wall_seconds": round(total_wall_seconds, 6),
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


def summarize_ablation_results(
    *,
    plan: dict[str, Any],
    checkpoint_info: dict[str, Any],
    slot_results: list[dict[str, Any]],
    evidence_tier: str = "deterministic_smoke",
    driver_kind: str | None = None,
    driver_name: str | None = None,
    cache_read_discount: float = 0.1,
) -> dict[str, Any]:
    """Aggregate per-arm and ABBA-paired post-checkpoint metrics and overhead checks."""
    if evidence_tier not in EVIDENCE_TIERS:
        raise ValueError(f"evidence_tier must be one of {EVIDENCE_TIERS}")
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
    dead_ends = set(checkpoint_info.get("dead_end_fingerprints", []))

    by_arm: dict[str, list[dict[str, Any]]] = {}
    for entry in slot_results:
        by_arm.setdefault(entry["arm_id"], []).append(entry)

    arm_summaries: dict[str, dict[str, Any]] = {}
    for arm_id, rows in sorted(by_arm.items()):
        contract = CANONICAL_ABLATION_ARMS[arm_id]
        net_deltas = [float(r["peak_score"]) - base_score for r in rows]
        final_deltas = [float(r["final_score"]) - base_score for r in rows]
        total_attempts = sum(len(r.get("attempted_fingerprints", [])) for r in rows)
        repeated_attempts = sum(
            sum(1 for fp in r.get("attempted_fingerprints", []) if fp in dead_ends)
            for r in rows
        )
        ctrl_sec = sum(float(r.get("control_plane_seconds", 0.0)) for r in rows)
        wall_sec = sum(float(r.get("total_wall_seconds", 0.0)) for r in rows)
        overhead_ratio = (ctrl_sec / wall_sec) if wall_sec > 0 else 0.0
        cached_in = sum(int(r.get("cached_input_tokens", 0)) for r in rows)
        uncached_in = sum(int(r.get("uncached_input_tokens", 0)) for r in rows)
        out_tok = sum(int(r.get("output_tokens", 0)) for r in rows)
        cold_prefill = sum(int(r.get("cold_prefill_tokens", 0)) for r in rows)
        cache_aware_input = round(uncached_in + cache_read_discount * cached_in, 2)
        billing_values = {r.get("billing_usd", "unknown") for r in rows}
        billing_usd: Any = "unknown"
        if all(isinstance(v, (int, float)) and math.isfinite(float(v)) for v in billing_values) and billing_values:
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
            "control_plane_overhead_ratio": round(overhead_ratio, 6),
            "control_plane_under_5pct": overhead_ratio < 0.05,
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
    pairs_by_id: dict[str, list[dict[str, Any]]] = {}
    for entry in slot_results:
        pairs_by_id.setdefault(entry["pair_id"], []).append(entry)

    abba_pairs: list[dict[str, Any]] = []
    counterexamples: list[dict[str, Any]] = []
    for pair_id, rows in sorted(pairs_by_id.items()):
        a_rows = [r for r in rows if r["abba_position"] in {"A1", "A2"}]
        b_rows = [r for r in rows if r["abba_position"] in {"B1", "B2"}]
        if not a_rows or not b_rows:
            continue
        treatment_id = b_rows[0]["arm_id"]
        a_delta = statistics.fmean(float(r["peak_score"]) - base_score for r in a_rows)
        b_delta = statistics.fmean(float(r["peak_score"]) - base_score for r in b_rows)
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

    all_under_5pct = all(item["control_plane_under_5pct"] for item in arm_summaries.values())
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
        "all_arms_control_plane_under_5pct": all_under_5pct,
        "arms": arm_summaries,
        "abba_pairs": abba_pairs,
        "counterexamples": counterexamples,
        "slots": slot_results,
    }


def render_ablation_markdown(summary: dict[str, Any]) -> str:
    lines = [
        f"# Checkpoint ABBA Ablation Summary (`{summary['task_id']}` / `{summary['stage']}`)",
        "",
        f"- **Evidence Tier**: `{summary['evidence_tier']}`",
        f"- **Driver**: `{summary.get('driver_name', 'unknown')}` (`{summary.get('driver_kind', 'unknown')}`)",
        f"- **Checkpoint SHA-256**: `{summary['checkpoint_sha256']}`",
        f"- **Checkpoint Score**: `{summary['checkpoint_score']}`",
        f"- **All Arms Control-Plane < 5%**: `{summary['all_arms_control_plane_under_5pct']}`",
        "",
        "| Arm | Attribution | Peak Delta | Dead-End Repeat | Ctrl Overhead | <5% | Peak Ctx | Cold Prefill | Cache-Aware In | Billing USD |",
        "|---|---|---:|---:|---:|:---:|---:|---:|---:|---|",
    ]
    for arm in summary["arms"].values():
        lines.append(
            f"| `{arm['arm_id']}` | `{arm['attribution_kind']}` | {arm['mean_peak_post_ckpt_delta']:+.4f} | "
            f"{arm['dead_end_repeat_rate']:.1%} | {arm['control_plane_overhead_ratio']:.2%} | "
            f"{'PASS' if arm['control_plane_under_5pct'] else 'FAIL'} | {arm['peak_context_tokens']} | "
            f"{arm['cold_prefill_tokens']} | {arm['cache_aware_effective_input_tokens']} | `{arm['billing_usd']}` |"
        )
    lines.extend(["", "## ABBA Paired Deltas vs Baseline", ""])
    for pair in summary["abba_pairs"]:
        lines.append(
            f"- `{pair['pair_id']}` (`{pair['attribution_kind']}`): "
            f"net_gain=`{pair['abba_paired_net_gain']:+.4f}`, "
            f"dead_end_repeat_reduction=`{pair['dead_end_repeat_rate_reduction']:+.1%}`"
        )
    return "\n".join(lines) + "\n"


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    tmp_path = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp_path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp_path, path)


def quarantine_shared_tmp_paths(
    watched_paths: list[Path] | tuple[Path, ...],
    *,
    quarantine_dir: Path | None = None,
    audit_log_path: Path | None = None,
    slot_id: str = "shared",
) -> dict[str, Any]:
    """Check watched shared /tmp sentinel paths; optionally quarantine stray entries atomically.

    When ``quarantine_dir`` is ``None`` (fail-closed default), any existing watched
    path raises ``RuntimeError`` without modifying the filesystem. When
    ``quarantine_dir`` is provided, stray entries are atomically relocated into a
    slot-scoped quarantine folder while tolerating concurrent sibling races
    (``FileNotFoundError``), a public-safe JSONL audit record (basenames only, no
    local absolute paths) is appended when ``audit_log_path`` is set, and the
    watched paths are re-verified fail-closed afterwards.
    """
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
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    safe_slot = "".join(ch if ch.isalnum() or ch in ("-", "_", ".") else "_" for ch in slot_id) or "shared"

    for idx, src in enumerate(present):
        dest_name = f"{stamp}-{safe_slot}-{idx:02d}-{src.name}"
        dest = qdir / dest_name
        try:
            os.replace(src, dest)
        except FileNotFoundError:
            # A concurrent sibling runner already quarantined this entry.
            continue
        except OSError:
            try:
                shutil.move(str(src), str(dest))
            except FileNotFoundError:
                continue
        record = {
            "schema_version": TMP_QUARANTINE_RECORD_SCHEMA,
            "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "slot_id": slot_id,
            "entry_name": src.name,
            "quarantined_name": dest_name,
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


def _slot_meets_active_target(
    record: dict[str, Any],
    *,
    min_active_hours_per_slot: float | None,
) -> bool:
    if min_active_hours_per_slot is None:
        return True
    active_hours = record.get("active_compute_hours")
    if active_hours is None and isinstance(record.get("active_compute_seconds"), (int, float)):
        active_hours = float(record["active_compute_seconds"]) / 3600.0
    if not isinstance(active_hours, (int, float)) or not math.isfinite(float(active_hours)):
        return False
    if record.get("active_target_met") is False:
        return False
    return float(active_hours) >= float(min_active_hours_per_slot)


def _load_resumable_slot_result(
    slot_summary_path: Path,
    *,
    slot: dict[str, Any],
    expected_sha256: str,
    min_active_hours_per_slot: float | None,
) -> dict[str, Any] | None:
    if not slot_summary_path.is_file():
        return None
    try:
        saved = json.loads(slot_summary_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(saved, dict):
        return None
    if saved.get("status") != "finished":
        return None
    if (
        saved.get("slot_index") != slot["slot_index"]
        or saved.get("arm_id") != slot["arm_id"]
        or saved.get("abba_position") != slot["abba_position"]
        or saved.get("pair_id") != slot["pair_id"]
        or saved.get("checkpoint_sha256") != expected_sha256
    ):
        return None
    if not _slot_meets_active_target(saved, min_active_hours_per_slot=min_active_hours_per_slot):
        return None
    return saved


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
    resume: bool = False,
    min_active_hours_per_slot: float | None = None,
    watched_tmp_paths: list[Path] | tuple[Path, ...] | None = None,
    tmp_quarantine_dir: Path | None = None,
) -> dict[str, Any]:
    """Verify checkpoint, enforce compute boundary, derive ABBA clones, run, and summarize."""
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
    compute_check = enforce_local_subscription_only(
        dict(os.environ if env is None else env),
        local_subscription_only=local_subscription_only,
    )
    verified = verify_bench_ckpt(checkpoint_root, expected_sha256=expected_sha256)
    plan = build_abba_schedule(
        checkpoint_sha256=expected_sha256,
        arm_ids=arm_ids,
        blocks=blocks,
        restore_mode=restore_mode,
    )
    output_dir = Path(output_dir).resolve()
    plan_path = output_dir / "ablation-plan.json"
    if output_dir.exists():
        if not resume:
            raise ValueError(f"Ablation output directory already exists: {output_dir}")
        if plan_path.is_file():
            existing_plan = json.loads(plan_path.read_text(encoding="utf-8"))
            if (
                existing_plan.get("checkpoint_sha256") != plan["checkpoint_sha256"]
                or existing_plan.get("plan_sha256") != plan["plan_sha256"]
                or existing_plan.get("baseline_arm_id") != plan["baseline_arm_id"]
                or existing_plan.get("treatment_arm_ids") != plan["treatment_arm_ids"]
                or existing_plan.get("blocks") != plan["blocks"]
                or existing_plan.get("restore_mode") != plan["restore_mode"]
            ):
                raise ValueError(
                    "Cannot resume ablation output directory: existing ablation-plan.json does not match "
                    "requested checkpoint_sha256/arms/blocks/restore_mode"
                )
    else:
        output_dir.mkdir(parents=True, mode=0o700)
    if not plan_path.exists():
        _atomic_write_json(plan_path, plan)

    audit_log_path = output_dir / "tmp-quarantine.jsonl" if tmp_quarantine_dir is not None else None
    quarantine_events_total = 0
    resumed_slot_count = 0
    slot_results: list[dict[str, Any]] = []
    for slot in plan["slots"]:
        slot_dirname = f"slot-{slot['slot_index']:02d}-{slot['arm_id']}-{slot['abba_position']}"
        clone_dir = output_dir / slot_dirname
        slot_summary_path = clone_dir / "slot-summary.json"
        if resume:
            reused = _load_resumable_slot_result(
                slot_summary_path,
                slot=slot,
                expected_sha256=expected_sha256,
                min_active_hours_per_slot=min_active_hours_per_slot,
            )
            if reused is not None:
                resumed_slot_count += 1
                slot_results.append(reused)
                continue
            if clone_dir.exists():
                shutil.rmtree(clone_dir)

        if watched_tmp_paths:
            qres = quarantine_shared_tmp_paths(
                watched_tmp_paths,
                quarantine_dir=tmp_quarantine_dir,
                audit_log_path=audit_log_path,
                slot_id=slot_dirname,
            )
            quarantine_events_total += int(qres["quarantined_count"])

        clone_info = restore_bench_ckpt(
            checkpoint_root=checkpoint_root,
            expected_sha256=expected_sha256,
            destination=clone_dir,
            mode=slot["restore_mode"],
            clone_id=f"s{slot['slot_index']:02d}-{slot['abba_position'].lower()}-{slot['arm_id']}",
        )
        with clone_exclusive_lock(clone_dir):
            run_result = driver(slot, clone_info, verified)
        slot_record: dict[str, Any] = {
            "schema_version": CKPT_ABLATION_SLOT_SUMMARY_SCHEMA,
            "status": "finished",
            "checkpoint_sha256": expected_sha256,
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
        }
        if min_active_hours_per_slot is not None:
            active_hours = slot_record.get("active_compute_hours")
            if active_hours is None and isinstance(slot_record.get("active_compute_seconds"), (int, float)):
                active_hours = round(float(slot_record["active_compute_seconds"]) / 3600.0, 6)
                slot_record["active_compute_hours"] = active_hours
            slot_record["active_target_hours"] = float(min_active_hours_per_slot)
            slot_record["active_target_met"] = _slot_meets_active_target(
                slot_record,
                min_active_hours_per_slot=min_active_hours_per_slot,
            )
        _atomic_write_json(slot_summary_path, slot_record)
        slot_results.append(slot_record)

    summary = summarize_ablation_results(
        plan=plan,
        checkpoint_info=verified,
        slot_results=slot_results,
        evidence_tier=evidence_tier,
        driver_kind=driver_kind,
        driver_name=driver_name,
    )
    summary["compute_boundary_check"] = compute_check
    summary["resume_used"] = bool(resume)
    summary["resumed_slot_count"] = resumed_slot_count
    summary["tmp_quarantine_events_count"] = quarantine_events_total
    if min_active_hours_per_slot is not None:
        summary["min_active_hours_per_slot"] = float(min_active_hours_per_slot)
        summary["all_slots_active_target_met"] = all(
            bool(s.get("active_target_met")) for s in slot_results
        )
    _atomic_write_json(output_dir / "ablation-summary.json", summary)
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
    p_smoke.add_argument("--resume", action="store_true", help="Resume an interrupted ablation output directory losslessly")
    p_smoke.add_argument("--min-active-hours-per-slot", type=float, default=None)

    args = parser.parse_args(argv)
    arms = tuple(args.arms) if args.arms else DEFAULT_FOUR_ARM_IDS
    if args.command == "plan":
        out = build_abba_schedule(
            checkpoint_sha256=args.checkpoint_sha256,
            arm_ids=arms,
            blocks=args.blocks,
            restore_mode=args.restore_mode,
        )
    else:
        out = run_ckpt_ablation(
            checkpoint_root=args.root.resolve(),
            expected_sha256=args.expected_sha256,
            output_dir=args.output.resolve(),
            arm_ids=arms,
            blocks=args.blocks,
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
