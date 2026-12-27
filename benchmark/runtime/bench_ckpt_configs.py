"""One-click checkpoint capture declarations and 12-16h stepped budget manifests.

Validates every generated capture declaration through the existing
``benchmark.runtime.checkpoint.parse_checkpoint_request`` owner so capture
contracts never drift from the runtime.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from benchmark.runtime.active_clock_ledger import EXCLUDED_NON_ACTIVE_KINDS, FORMAL_SLOT_MIN_ACTIVE_SECONDS
from benchmark.runtime.checkpoint import parse_checkpoint_request


CAPTURE_MANIFEST_SCHEMA = "bench_ckpt_long_horizon_manifest_v0"

# Stepped 12-16h (43200-57600s) capture schedule matching maintainer guidance:
# early (~1.5-2h), mid plateau (~4-6h), deep high-context/dead-end (~8-10h).
DEFAULT_STEPPED_MILESTONES: tuple[dict[str, Any], ...] = (
    {
        "stage": "early_baseline",
        "target_elapsed_seconds_min": 5400,
        "target_elapsed_seconds_max": 7200,
        "trigger_condition": "fresh_replan_after_initial_baseline",
        "non_destructive_double_restore_required": True,
        "ablation_branch_priority": "secondary",
    },
    {
        "stage": "mid_plateau",
        "target_elapsed_seconds_min": 14400,
        "target_elapsed_seconds_max": 21600,
        "trigger_condition": "fresh_replan_at_valid_feedback_plateau",
        "non_destructive_double_restore_required": True,
        "ablation_branch_priority": "primary",
    },
    {
        "stage": "deep_high_context",
        "target_elapsed_seconds_min": 28800,
        "target_elapsed_seconds_max": 36000,
        "trigger_condition": "fresh_replan_after_multi_dead_end_accumulation",
        "non_destructive_double_restore_required": True,
        "ablation_branch_priority": "primary",
    },
)

DEFAULT_FAULT_ONLY_STOP_POLICY: dict[str, Any] = {
    "abort_on_plateau": False,
    "abort_on_dead_end": False,
    "abort_on_no_score_gain_window": False,
    "process_hang_seconds": None,
    "max_consecutive_scorer_crashes": 3,
    "stale_blocker_coma_turns": 5,
    "preserve_recoverable_state_on_fault": True,
}

AUTHORIZED_COMPUTE_BOUNDARY: dict[str, Any] = {
    "local_subscription_only": True,
    "allowed_providers": ["local_agy_google_ai_ultra", "local_gpt_codex_subscription_pool"],
    "forbidden_billing_paths": [
        "external_pay_per_token_commercial_api_key",
        "external_paid_cloud_host_or_compute_rental",
        "automatic_billing_fallback",
    ],
    "billing_usd_policy": "unknown_for_fixed_subscription",
}

TARGET_BENCHMARK_PROFILES: dict[str, dict[str, Any]] = {
    "ad_placement_optimization": {
        "task_id": "ad_placement_optimization",
        "domain": "deterministic_combinatorial_optimization",
        "timeout_seconds": 43200,
        "max_window_seconds": 57600,
        "submission_cooldown_seconds": 3600,
        "target_mid_plateau_hint": "post-greedy simulated-annealing / local-search plateau (~993M/1B on 50 frozen hidden cases)",
        "parity_checks": [
            "initial_code_sha256",
            "disjoint_local_dev_and_frozen_50_hidden_case_judge_parity",
            "deterministic_double_restore_score_match",
        ],
    },
    "grid_turing_robot": {
        "task_id": "grid_turing_robot",
        "domain": "deterministic_algorithm_optimization",
        "timeout_seconds": 43200,
        "max_window_seconds": 57600,
        "submission_cooldown_seconds": 3600,
        "target_mid_plateau_hint": "3rd valid feedback plateau (~50/100)",
        "parity_checks": [
            "initial_code_sha256",
            "scorer_binary_or_script_sha256",
            "deterministic_double_restore_score_match",
        ],
    },
    "vliw_kernel_optimization": {
        "task_id": "vliw_kernel_optimization",
        "domain": "deterministic_cycle_optimization",
        "metric_direction": "lower_is_better",
        "timeout_seconds": 43200,
        "max_window_seconds": 57600,
        "submission_cooldown_seconds": 3600,
        "target_mid_plateau_hint": "cycle bottleneck localization after initial vectorization",
        "source_parity_pin": {
            "edgebench_ref": "476b34d17e759a7dbcf9ec36a12ff42b757b462a",
            "edgebench_patch": "benchmark/edgebench/compatibility/nonfinite-checkpoint-v2.patch",
            "upstream_anthropic_ref": "5452f74bd",
        },
        "parity_checks": [
            "initial_code_vs_anthropic_5452f74bd",
            "scorer_cycle_count_and_correctness_parity",
            "deterministic_double_restore_score_match",
        ],
    },
    "ffmpeg_deterministic_opt": {
        "task_id": "ffmpeg_deterministic_opt",
        "domain": "deterministic_systems_kernel_optimization",
        "timeout_seconds": 43200,
        "max_window_seconds": 57600,
        "submission_cooldown_seconds": 1800,
        "target_mid_plateau_hint": "post-baseline SIMD/algorithmic plateau",
        "parity_checks": [
            "initial_code_sha256",
            "deterministic_output_checksum_and_timing_harness",
            "deterministic_double_restore_score_match",
        ],
    },
}


def build_one_click_capture_request(
    *,
    task_id: str,
    checkpoints_root: str = "/logs/agent/checkpoints",
    workspace_path: str = "/home/workspace",
    extra_components: list[dict[str, str]] | None = None,
    timeout_seconds: int = 43200,
    purpose: str = "12h stepped entity bench-ckpt capture for ABBA ablation",
) -> dict[str, Any]:
    """Build and validate a one-click fresh_replan controller_handoff capture request."""
    if task_id not in TARGET_BENCHMARK_PROFILES:
        raise ValueError(f"Unsupported task_id={task_id!r}; expected one of {sorted(TARGET_BENCHMARK_PROFILES)}")
    if type(timeout_seconds) is not int or not 43200 <= timeout_seconds <= 57600:
        raise ValueError("Long-horizon capture timeout_seconds must be an integer in [43200, 57600]")
    components = [{"id": "task_workspace", "source_path": workspace_path}]
    if extra_components:
        components.extend(extra_components)
    request: dict[str, Any] = {
        "destination": checkpoints_root,
        "components": components,
        "trigger": "fresh_replan",
        "controller_handoff": True,
        "native_session": True,
        "loopx_state": True,
        "evaluation_opportunity": True,
        "point_metadata": {
            "purpose": purpose,
            "task_id": task_id,
            "timeout_seconds": timeout_seconds,
            "stepped_milestones": [m["stage"] for m in DEFAULT_STEPPED_MILESTONES],
            "fault_only_stop_policy": DEFAULT_FAULT_ONLY_STOP_POLICY,
        },
    }
    # Validate through the existing checkpoint.py request parser (single owner).
    parse_checkpoint_request(json.dumps(request).encode("utf-8"))
    return request


def build_long_horizon_study_manifest() -> dict[str, Any]:
    """Return the complete public-safe 12-16h capture & ABBA ablation manifest."""
    capture_requests = {
        task_id: build_one_click_capture_request(task_id=task_id)
        for task_id in sorted(TARGET_BENCHMARK_PROFILES)
    }
    return {
        "schema_version": CAPTURE_MANIFEST_SCHEMA,
        "compute_boundary": AUTHORIZED_COMPUTE_BOUNDARY,
        "formal_abba_active_compute_policy": {
            "min_active_seconds_per_slot": FORMAL_SLOT_MIN_ACTIVE_SECONDS,
            "min_active_seconds_per_abba_block": 4 * FORMAL_SLOT_MIN_ACTIVE_SECONDS,
            "excluded_non_active_intervals": list(EXCLUDED_NON_ACTIVE_KINDS),
            "short_run_disposition": "diagnostic_only_zero_formal_credit",
        },
        "fault_only_stop_policy": DEFAULT_FAULT_ONLY_STOP_POLICY,
        "stepped_milestones": list(DEFAULT_STEPPED_MILESTONES),
        "targets": TARGET_BENCHMARK_PROFILES,
        "one_click_capture_requests": capture_requests,
        "smoke_gate": {
            "max_duration_seconds": 900,
            "required_checks": [
                "single_command_bench_ckpt_pack",
                "qualify_checkpoint_joint_double_clean_restore_100pct_score_match",
                "managed_and_attached_dual_mode_isolation",
                "historical_side_effect_replay_rejection",
                "summary_only_archive_rejection",
                "ckpt_ablation_abba_full_smoke",
            ],
            "block_long_horizon_on_smoke_failure": True,
        },
    }


def load_study_manifest(path: Path) -> dict[str, Any]:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema_version") != CAPTURE_MANIFEST_SCHEMA:
        raise ValueError("Invalid long-horizon study manifest schema")
    for task_id, req in (data.get("one_click_capture_requests") or {}).items():
        parse_checkpoint_request(json.dumps(req).encode("utf-8"))
    return data
