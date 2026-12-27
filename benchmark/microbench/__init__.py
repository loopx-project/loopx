"""Offline context replay, bounded model usage and behavioral checks.

M1–M3 run by default. M4 retrieval and M5 Vision reentry are opt-in offline
suites. Long-horizon experiments remain separate.
"""

from __future__ import annotations

from .m4_live_replay import run_m4_live_pilot
from .m4_session_retrieval import (
    M4_SCENARIO_IDS,
    M4A_SCENARIO_ID,
    M4B_SCENARIO_ID,
    run_m4_tier0_gate,
)
from .metrics import (
    MICROBENCH_DIFF_SCHEMA_VERSION,
    MICROBENCH_RECEIPT_SCHEMA_VERSION,
    BehaviorConstraintResult,
    EfficiencyMetrics,
    assert_public_safe_payload,
    collect_codex_rollout_metrics,
    compare_base_vs_head_efficiency,
    measure_text_tokens,
)
from .models import (
    DEFAULT_ARK_FLASH_MODEL,
    DEFAULT_CODEX_MODEL,
)
from .scenarios import (
    MICROBENCH_SCENARIO_IDS,
    prepare_m1_fixture,
    prepare_m2_fixture,
    prepare_m3_fixture,
    run_m1_deterministic_arm,
    run_m2_deterministic_arm,
    run_m3_deterministic_arm,
)
from .tier0 import run_tier0_differential
from .tier1 import run_tier1_dual_model_suite

__all__ = [
    "BehaviorConstraintResult",
    "DEFAULT_ARK_FLASH_MODEL",
    "DEFAULT_CODEX_MODEL",
    "EfficiencyMetrics",
    "M4A_SCENARIO_ID",
    "M4B_SCENARIO_ID",
    "M4_SCENARIO_IDS",
    "MICROBENCH_DIFF_SCHEMA_VERSION",
    "MICROBENCH_RECEIPT_SCHEMA_VERSION",
    "MICROBENCH_SCENARIO_IDS",
    "assert_public_safe_payload",
    "collect_codex_rollout_metrics",
    "compare_base_vs_head_efficiency",
    "measure_text_tokens",
    "prepare_m1_fixture",
    "prepare_m2_fixture",
    "prepare_m3_fixture",
    "run_m1_deterministic_arm",
    "run_m2_deterministic_arm",
    "run_m3_deterministic_arm",
    "run_m4_live_pilot",
    "run_m4_tier0_gate",
    "run_tier0_differential",
    "run_tier1_dual_model_suite",
]
