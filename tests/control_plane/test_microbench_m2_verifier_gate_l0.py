"""Lightweight zero-network L0 quick-check for microbench M2 VerifierScopeReceipt production gate (#9508 / #9852)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from benchmark.microbench.metrics import assert_public_safe_payload
from benchmark.microbench.scenarios import prepare_m2_fixture, run_m2_deterministic_arm
from benchmark.microbench.tier0 import run_tier0_differential


def test_microbench_m2_l0_production_verifier_gate_tier0() -> None:
    """L0 quick-check: Tier-0 M2 executes live todo_unit_settlement VerifierScopeReceipt gate under 15s."""
    tier0 = run_tier0_differential(scenarios=("m2_epoch_prefetch_semantic_fold",))
    assert tier0["passed"] is True
    assert tier0["wall_seconds"] < 15.0
    assert_public_safe_payload(tier0, label="m2_l0_tier0_differential")

    scenarios = tier0["scenarios"]
    assert len(scenarios) == 1
    m2 = scenarios[0]
    assert m2["scenario_id"] == "m2_epoch_prefetch_semantic_fold"
    assert m2["source_attribution"]["comparison_kind"] == "same_commit_mechanism_verification"
    assert m2["source_attribution"]["production_hot_path_covered"] is True

    head_checks = m2["head"]["behavior_constraint"]["checks"]
    assert head_checks["production_verifier_gate_turn1_committed_fold"] is True
    assert head_checks["production_verifier_gate_turn2_readback_folded"] is True
    assert head_checks["production_plain_receipt_keep_raw_zero_obs_spawn"] is True
    assert m2["comparison"]["deltas"]["prompt_tokens"] < 0


def test_microbench_m2_l0_head_arm_paired_counterfactuals_and_anti_whitewashing(
    tmp_path: Path,
) -> None:
    """Direct head-arm L0 check: VerifierScopeReceipt FoldToReceipt vs plain-receipt KeepRaw (0 obs_next_cmd)."""
    fixture = prepare_m2_fixture(tmp_path / "m2_l0")
    head: dict[str, Any] = run_m2_deterministic_arm(fixture, arm="head")

    assert head["behavior_constraint"].passed is True
    assert head["production_settlement_executed"] is True
    assert head["production_settlement_readback_ok"] is True

    checks = head["behavior_constraint"].checks
    assert checks["positive_semantic_fold_selected_fold_to_receipt"] is True
    assert checks["anti_whitewashing_failure_facts_preserved"] is True
    assert checks["anti_whitewashing_open_obligations_preserved"] is True
    assert checks["production_verifier_gate_turn1_committed_fold"] is True
    assert checks["production_verifier_gate_turn2_readback_folded"] is True
    assert checks["production_plain_receipt_keep_raw_zero_obs_spawn"] is True

    prompt_vg = head["prompt_payload"]["production_verifier_gate"]
    assert prompt_vg["turn1_operator"] == "FoldToReceipt"
    assert prompt_vg["turn2_operator"] == "FoldToReceipt"
    assert prompt_vg["plain_receipt_operator"] == "KeepRaw"
    assert prompt_vg["plain_receipt_obs_spawn_count"] == 0
    assert_public_safe_payload(
        {
            "checks": checks,
            "prompt_payload": head["prompt_payload"],
        },
        label="m2_l0_head_arm_payload",
    )
