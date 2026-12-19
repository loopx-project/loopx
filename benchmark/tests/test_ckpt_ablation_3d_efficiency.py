"""Unit and negative-case tests for 3D control-plane efficiency & trajectory auditing."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from benchmark.runtime.ckpt_ablation import (
    CANONICAL_ABLATION_ARMS,
    SlotBudgetPolicy,
    build_abba_schedule,
    summarize_ablation_results,
)
from benchmark.runtime.trajectory_efficiency_audit import (
    LONG_HORIZON_AUTO_FOLD_MIN_NET_SAVINGS_TOKENS,
    TRAJECTORY_EFFICIENCY_AUDIT_SCHEMA,
    audit_agy_transcript_3d,
    audit_codex_rollout_3d,
    compact_oversized_tool_output_for_fold,
    evaluate_checkpoint_ratchet_trigger,
    evaluate_long_horizon_auto_fold_gate,
    parse_agy_stream_json_turn,
)


def _sample_plan_and_ckpt(base_score: float = 1108.0) -> tuple[dict, dict]:
    sha = "a" * 64
    plan = build_abba_schedule(
        checkpoint_sha256=sha,
        arm_ids=("arm0_baseline", "arm1_auto_fold"),
        blocks=1,
        slot_budget=SlotBudgetPolicy(active_compute_seconds=7200),
    )
    ckpt = {
        "task_id": "vliw_kernel_optimization",
        "stage": "mid_plateau",
        "score": base_score,
        "dead_end_fingerprints": ["dead-1"],
    }
    return plan, ckpt


def _slot_row(
    *,
    slot_index: int,
    position: str,
    arm_id: str,
    peak_score: float,
    coverage_mode: str = "wrapper_only",
    ctrl_sec: float = 0.0005,
    active_sec: float = 7200.0,
    paused_sec: float = 0.0,
    total_tool_steps: int = 60,
    cp_tool_steps: int = 0,
    wasted_tool_steps: int = 5,
    cumulative_token_steps: int = 8_000_000,
    usage_steps_done: int = 60,
    cp_token_steps: int = 80_000,
    oversized_tokens: int = 20_000,
    total_tool_out_tokens: int = 30_000,
    oversized_token_steps: int = 900_000,
    cached_in: int = 7_700_000,
    uncached_in: int = 300_000,
    cold_prefill: int = 45_000,
) -> dict:
    return {
        "slot_index": slot_index,
        "pair_id": "pair-b1-arm1_auto_fold",
        "abba_position": position,
        "arm_id": arm_id,
        "restore_mode": "managed_runtime",
        "clone_id": f"c{slot_index}",
        "restored_score_verified": True,
        "driver_kind": "local_subscription_driver",
        "driver_name": "test_real_driver",
        "status": "completed",
        "stop_reason": "completed_budget",
        "effective_turns": 12,
        "attempted_fingerprints": [f"fp-{slot_index}"],
        "final_score": peak_score,
        "peak_score": peak_score,
        "control_plane_seconds": ctrl_sec,
        "total_wall_seconds": active_sec + paused_sec,
        "active_compute_seconds": active_sec,
        "paused_quota_wait_seconds": paused_sec,
        "quota_pause_count": 1 if paused_sec > 0 else 0,
        "control_plane_coverage_mode": coverage_mode,
        "total_tool_steps": total_tool_steps,
        "control_plane_tool_steps": cp_tool_steps,
        "wasted_tool_steps": wasted_tool_steps,
        "cumulative_token_steps": cumulative_token_steps,
        "usage_steps_done": usage_steps_done,
        "control_plane_context_tokens": 2_000,
        "control_plane_token_steps": cp_token_steps,
        "oversized_tool_output_count": 4,
        "oversized_tool_output_tokens": oversized_tokens,
        "total_tool_output_tokens": total_tool_out_tokens,
        "oversized_tool_output_token_steps": oversized_token_steps,
        "peak_context_tokens": 210_000,
        "cold_prefill_tokens": cold_prefill,
        "cached_input_tokens": cached_in,
        "uncached_input_tokens": uncached_in,
        "output_tokens": 120_000,
        "cache_cliff_count": 1,
        "billing_usd": "unknown",
        "anomalies": [],
    }


def test_wrapper_only_cannot_falsely_certify_full_3d_control_plane_pass() -> None:
    plan, ckpt = _sample_plan_and_ckpt(base_score=1108.0)
    slots = [
        _slot_row(slot_index=1, position="A1", arm_id="arm0_baseline", peak_score=1096.0, coverage_mode="wrapper_only"),
        _slot_row(slot_index=2, position="B1", arm_id="arm1_auto_fold", peak_score=1069.0, coverage_mode="wrapper_only"),
        _slot_row(slot_index=3, position="B2", arm_id="arm1_auto_fold", peak_score=1080.0, coverage_mode="wrapper_only"),
        _slot_row(slot_index=4, position="A2", arm_id="arm0_baseline", peak_score=1100.0, coverage_mode="wrapper_only"),
    ]
    summary = summarize_ablation_results(
        plan=plan,
        checkpoint_info=ckpt,
        slot_results=slots,
        evidence_tier="long_horizon_real_subscription",
        score_direction="lower_is_better",
    )

    # Direction-aware paired gain: B mean saving = (39 + 28)/2 = 33.5 vs A mean saving = (12 + 8)/2 = 10.0 -> +23.5
    assert summary["score_direction"] == "lower_is_better"
    assert summary["abba_pairs"][0]["abba_paired_net_gain"] == pytest.approx(23.5)
    assert summary["arms"]["arm1_auto_fold"]["mean_peak_post_ckpt_delta"] == pytest.approx(33.5)

    # Outer wrapper wall-clock <5% passes, BUT full 3D verification MUST remain False with explicit unmeasured boundaries.
    assert summary["all_arms_control_plane_under_5pct"] is True
    assert summary["all_arms_three_dim_control_plane_verified"] is False
    arm_b = summary["arms"]["arm1_auto_fold"]
    assert arm_b["control_plane_coverage_mode"] == "wrapper_only"
    assert arm_b["three_dim_overhead_status"] == "partial_wrapper_only"
    assert arm_b["three_dim_overhead_under_5pct"] is False
    assert set(arm_b["unmeasured_control_plane_boundaries"]) == {
        "loopx_cli_tool_step_tax",
        "loopx_cli_context_token_steps_tax",
    }
    assert arm_b["tool_call_efficiency"]["control_plane_tool_step_under_5pct"] is None
    assert arm_b["context_occupancy_efficiency"]["control_plane_context_under_5pct"] is None
    assert arm_b["tool_call_efficiency"]["tool_steps_per_score_gain"] == pytest.approx(120 / 67.0, rel=1e-3)
    assert arm_b["cache_and_prefill_efficiency"]["cold_prefill_ratio"] == pytest.approx(0.15)


def test_full_cli_3d_gate_fails_on_tool_step_or_context_tax_even_if_wall_clock_passes() -> None:
    plan, ckpt = _sample_plan_and_ckpt(base_score=1108.0)

    # Case 1: All 3 dimensions < 5% -> PASS
    pass_slots = [
        _slot_row(slot_index=1, position="A1", arm_id="arm0_baseline", peak_score=1098.0, coverage_mode="full_control_plane_cli", cp_tool_steps=2, cp_token_steps=160_000),
        _slot_row(slot_index=2, position="B1", arm_id="arm1_auto_fold", peak_score=1080.0, coverage_mode="full_control_plane_cli", cp_tool_steps=2, cp_token_steps=160_000),
        _slot_row(slot_index=3, position="B2", arm_id="arm1_auto_fold", peak_score=1082.0, coverage_mode="full_control_plane_cli", cp_tool_steps=2, cp_token_steps=160_000),
        _slot_row(slot_index=4, position="A2", arm_id="arm0_baseline", peak_score=1096.0, coverage_mode="full_control_plane_cli", cp_tool_steps=2, cp_token_steps=160_000),
    ]
    passed = summarize_ablation_results(
        plan=plan,
        checkpoint_info=ckpt,
        slot_results=pass_slots,
        evidence_tier="long_horizon_real_subscription",
        score_direction="lower_is_better",
    )
    assert passed["all_arms_three_dim_control_plane_verified"] is True
    assert passed["arms"]["arm1_auto_fold"]["three_dim_overhead_status"] == "pass"

    # Case 2: Wall clock is 0.00001%, BUT control-plane tool steps = 10% (>=5%) -> FAIL
    tool_fail_slots = [
        _slot_row(slot_index=1, position="A1", arm_id="arm0_baseline", peak_score=1098.0, coverage_mode="full_control_plane_cli", cp_tool_steps=2, cp_token_steps=160_000),
        _slot_row(slot_index=2, position="B1", arm_id="arm1_auto_fold", peak_score=1080.0, coverage_mode="full_control_plane_cli", total_tool_steps=60, cp_tool_steps=6, cp_token_steps=160_000),
        _slot_row(slot_index=3, position="B2", arm_id="arm1_auto_fold", peak_score=1082.0, coverage_mode="full_control_plane_cli", total_tool_steps=60, cp_tool_steps=6, cp_token_steps=160_000),
        _slot_row(slot_index=4, position="A2", arm_id="arm0_baseline", peak_score=1096.0, coverage_mode="full_control_plane_cli", cp_tool_steps=2, cp_token_steps=160_000),
    ]
    tool_failed = summarize_ablation_results(
        plan=plan,
        checkpoint_info=ckpt,
        slot_results=tool_fail_slots,
        evidence_tier="long_horizon_real_subscription",
        score_direction="lower_is_better",
    )
    assert tool_failed["all_arms_control_plane_under_5pct"] is True
    assert tool_failed["all_arms_three_dim_control_plane_verified"] is False
    assert tool_failed["arms"]["arm1_auto_fold"]["three_dim_overhead_status"] == "fail"
    assert tool_failed["arms"]["arm1_auto_fold"]["tool_call_efficiency"]["control_plane_tool_step_under_5pct"] is False

    # Case 3: Wall clock and tool steps < 5%, BUT context token-steps share = 10% (>=5%) -> FAIL
    ctx_fail_slots = [
        _slot_row(slot_index=1, position="A1", arm_id="arm0_baseline", peak_score=1098.0, coverage_mode="full_control_plane_cli", cp_tool_steps=2, cp_token_steps=160_000),
        _slot_row(slot_index=2, position="B1", arm_id="arm1_auto_fold", peak_score=1080.0, coverage_mode="full_control_plane_cli", cp_tool_steps=2, cumulative_token_steps=8_000_000, cp_token_steps=800_000),
        _slot_row(slot_index=3, position="B2", arm_id="arm1_auto_fold", peak_score=1082.0, coverage_mode="full_control_plane_cli", cp_tool_steps=2, cumulative_token_steps=8_000_000, cp_token_steps=800_000),
        _slot_row(slot_index=4, position="A2", arm_id="arm0_baseline", peak_score=1096.0, coverage_mode="full_control_plane_cli", cp_tool_steps=2, cp_token_steps=160_000),
    ]
    ctx_failed = summarize_ablation_results(
        plan=plan,
        checkpoint_info=ckpt,
        slot_results=ctx_fail_slots,
        evidence_tier="long_horizon_real_subscription",
        score_direction="lower_is_better",
    )
    assert ctx_failed["all_arms_three_dim_control_plane_verified"] is False
    assert ctx_failed["arms"]["arm1_auto_fold"]["three_dim_overhead_status"] == "fail"
    assert ctx_failed["arms"]["arm1_auto_fold"]["context_occupancy_efficiency"]["control_plane_context_under_5pct"] is False


def test_slot_budget_policy_and_real_mechanism_contract_projection() -> None:
    # 30-minute slot rejected for long_horizon_real_subscription unless explicitly diagnostic
    short_policy = SlotBudgetPolicy(active_compute_seconds=1800)
    with pytest.raises(ValueError, match="long_horizon_slot_budget_too_short"):
        short_policy.validate_for_evidence_tier("long_horizon_real_subscription")
    SlotBudgetPolicy(active_compute_seconds=1800, allow_short_slot_diagnostic=True).validate_for_evidence_tier(
        "long_horizon_real_subscription"
    )
    SlotBudgetPolicy(active_compute_seconds=7200).validate_for_evidence_tier("long_horizon_real_subscription")

    with pytest.raises(ValueError, match="exclude_quota_wait_from_budget=True"):
        SlotBudgetPolicy(active_compute_seconds=7200, exclude_quota_wait_from_budget=False)

    fold_params = CANONICAL_ABLATION_ARMS["arm1_auto_fold"].to_core_turn_execution_params()
    assert fold_params["cli_semantic_unit_fold"]["min_net_savings_tokens"] == LONG_HORIZON_AUTO_FOLD_MIN_NET_SAVINGS_TOKENS
    assert fold_params["cli_semantic_unit_fold"]["workload_profile"] == "long_horizon"

    ratchet_params = CANONICAL_ABLATION_ARMS["arm3b_selective_reset_only"].to_core_turn_execution_params()
    assert ratchet_params["checkpoint_ratchet"]["enabled"] is True
    assert ratchet_params["checkpoint_ratchet"]["min_stall_steps"] == 3
    assert ratchet_params["checkpoint_ratchet"]["rollback_on_regression"] is True


def test_parse_agy_stream_json_prevents_zero_usage_quota_peak_inflation(tmp_path: Path) -> None:
    # Normal multi-step turn: sums step_update records rather than cumulative result.usage
    ok_stream = tmp_path / "turn_01.stream.jsonl"
    ok_stream.write_text(
        "\n".join([
            json.dumps({"type": "init", "conversation_id": "conv-123"}),
            json.dumps({"type": "step_update", "state": "DONE", "usage": {"input_tokens": 10_000, "cache_read_tokens": 90_000, "output_tokens": 500, "thinking_tokens": 200}}),
            json.dumps({"type": "step_update", "state": "DONE", "usage": {"input_tokens": 5_000, "cache_read_tokens": 105_000, "output_tokens": 400, "thinking_tokens": 100}}),
            json.dumps({"type": "result", "status": "SUCCESS", "usage": {"input_tokens": 999_999, "cache_read_tokens": 9_999_999, "output_tokens": 50_000}}),
        ]) + "\n",
        encoding="utf-8",
    )
    parsed = parse_agy_stream_json_turn(ok_stream)
    assert parsed["conversation_id"] == "conv-123"
    assert parsed["usage_steps_done"] == 2
    assert parsed["uncached_input_tokens"] == 15_000
    assert parsed["cache_read_tokens"] == 195_000
    assert parsed["peak_step_context_tokens"] == 110_000
    assert parsed["cumulative_token_steps"] == 210_000
    assert parsed["quota_exhausted"] is False

    # Quota-exhausted resumed turn (0 step_update records, huge cumulative result.usage): Peak Ctx MUST stay 0!
    quota_stream = tmp_path / "turn_07_quota.stream.jsonl"
    quota_stream.write_text(
        "\n".join([
            json.dumps({"type": "init", "conversation_id": "conv-123"}),
            json.dumps({"type": "error", "message": "HTTP 429: You have exhausted your capacity on this model. Your quota will reset after 2h."}),
            json.dumps({"type": "result", "status": "PARTIAL_RC_3", "usage": {"input_tokens": 205_000, "cache_read_tokens": 4_290_000, "output_tokens": 116_000}}),
        ]) + "\n",
        encoding="utf-8",
    )
    qparsed = parse_agy_stream_json_turn(quota_stream)
    assert qparsed["quota_exhausted"] is True
    assert qparsed["usage_steps_done"] == 0
    assert qparsed["peak_step_context_tokens"] == 0
    assert qparsed["cumulative_token_steps"] == 0
    assert qparsed["result_usage_ignored_on_zero_steps"] is True


def test_audit_agy_transcript_and_codex_rollout_3d_metrics(tmp_path: Path) -> None:
    # 1. Antigravity transcript_full.jsonl with step-weighted token-steps multiplier
    agy_tr = tmp_path / "transcript_full.jsonl"
    big_out = "x" * 8000  # ~2000 tokens entering after step 1 -> persists for 2 remaining steps -> 4000 token-steps
    records = [
        {"type": "USER_INPUT", "content": "A" * 400},  # ~100 tokens * 3 steps = 300 token-steps
        {"type": "PLANNER_RESPONSE", "input_tokens": 20_000, "cache_read_tokens": 0, "output_tokens": 500, "tool_calls": [{"name": "read_file", "args": {"Path": "solution.py"}}]},
        {"type": "GENERIC", "content": big_out, "exit_code": 0},
        {"type": "PLANNER_RESPONSE", "input_tokens": 4_000, "cache_read_tokens": 20_000, "output_tokens": 400, "tool_calls": [{"name": "run_command", "args": {"CommandLine": "pytest -q"}}]},
        {"type": "GENERIC", "content": "Command exited with code 1\nAssertionError", "exit_code": 1},
        {"type": "PLANNER_RESPONSE", "input_tokens": 2_000, "cache_read_tokens": 24_000, "output_tokens": 300, "tool_calls": [{"name": "run_command", "args": {"CommandLine": "pytest -q"}}]},
        {"type": "GENERIC", "content": "OK", "exit_code": 0},
    ]
    agy_tr.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
    agy_audit = audit_agy_transcript_3d(
        agy_tr,
        base_score=2189.0,
        best_score=2159.0,
        score_direction="lower_is_better",
    )
    assert agy_audit["schema_version"] == TRAJECTORY_EFFICIENCY_AUDIT_SCHEMA
    assert agy_audit["planner_steps"] == 3
    assert agy_audit["tool_call_efficiency"]["total_tool_steps"] == 3
    assert agy_audit["tool_call_efficiency"]["failed_tool_steps"] == 1
    assert agy_audit["tool_call_efficiency"]["duplicate_command_steps"] == 1
    assert agy_audit["tool_call_efficiency"]["score_gain"] == pytest.approx(30.0)
    assert agy_audit["context_occupancy_efficiency"]["cumulative_token_steps"] == 70_000
    assert agy_audit["context_occupancy_efficiency"]["control_plane_token_steps"] == 300
    assert agy_audit["context_occupancy_efficiency"]["oversized_tool_output_count"] == 1
    assert agy_audit["context_occupancy_efficiency"]["oversized_tool_output_token_steps"] == 4000

    # 2. Native Codex rollout with LoopX context-read vs solver calls and cache cliff detection
    codex_ro = tmp_path / "rollout.jsonl"
    codex_events = [
        {"type": "event_msg", "payload": {"type": "token_count", "info": {"last_token_usage": {"input_tokens": 100_000, "cached_input_tokens": 95_000, "output_tokens": 500}}}},
        {"type": "response_item", "payload": {"type": "function_call", "call_id": "c1", "name": "exec_command", "arguments": json.dumps({"cmd": "loopx quota context-read --select /task"})}},
        {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "c1", "output": "Z" * 16_500}},
        {"type": "event_msg", "payload": {"type": "token_count", "info": {"last_token_usage": {"input_tokens": 110_000, "cached_input_tokens": 40_000, "output_tokens": 500}}}},
        {"type": "response_item", "payload": {"type": "function_call", "call_id": "c2", "name": "exec_command", "arguments": json.dumps({"cmd": "python3 solution.py"})}},
        {"type": "response_item", "payload": {"type": "function_call_output", "call_id": "c2", "output": "score=1098"}},
    ]
    codex_ro.write_text("\n".join(json.dumps(e) for e in codex_events) + "\n", encoding="utf-8")
    codex_audit = audit_codex_rollout_3d(codex_ro)
    assert codex_audit["control_plane_coverage_mode"] == "full_control_plane_cli"
    assert codex_audit["tool_call_efficiency"]["control_plane_tool_steps"] == 1
    assert codex_audit["tool_call_efficiency"]["control_plane_tool_step_ratio"] == pytest.approx(0.5)
    assert codex_audit["cache_and_prefill_efficiency"]["cache_cliff_count"] == 1
    assert codex_audit["cache_and_prefill_efficiency"]["cache_cliff_uncached_tokens"] == 70_000
    assert codex_audit["context_occupancy_efficiency"]["oversized_tool_output_count"] == 1


def test_auto_fold_4096_gate_compaction_and_ratchet_triggers() -> None:
    # Marginal fold rejected under 4096 cache-amortization floor
    low = evaluate_long_horizon_auto_fold_gate(baseline_tokens=5_000, replacement_tokens=1_000)
    assert low["should_fold"] is False
    assert low["fallback_reason"] == "below_long_horizon_cache_amortization_floor"

    # Deep fold passes 4096 cache-amortization floor
    high = evaluate_long_horizon_auto_fold_gate(baseline_tokens=60_000, replacement_tokens=8_000)
    assert high["should_fold"] is True
    assert high["amortized_net_savings_tokens"] == 51_600

    # Oversized tool output compaction preserves sha256 + head/tail
    blob = "HEAD-" + ("a" * 10_000) + "-TAIL"
    compacted = compact_oversized_tool_output_for_fold(blob, source_ref="solution.py")
    assert compacted["compacted"] is True
    assert compacted["bytes_saved"] > 7_000
    assert "HEAD-" in compacted["text"]
    assert "-TAIL" in compacted["text"]
    assert compacted["sha256"][:16] in compacted["text"]

    # Grid Turn-2 regression counterexample (2159 -> 2166) immediately triggers rollback
    reg = evaluate_checkpoint_ratchet_trigger(
        best_score=2159.0,
        observed_score=2166.0,
        eval_passed=True,
        score_direction="lower_is_better",
        consecutive_non_advancing_turns=1,
        min_stall_steps=3,
    )
    assert reg["action"] == "rollback_incumbent_only"
    assert reg["restore_incumbent"] is True
    assert reg["fork_clean_session"] is False

    # 3 consecutive zero-gain turns trigger rollback + counterfactual fork
    stall = evaluate_checkpoint_ratchet_trigger(
        best_score=1108.0,
        observed_score=1108.0,
        eval_passed=True,
        score_direction="lower_is_better",
        consecutive_non_advancing_turns=3,
        min_stall_steps=3,
    )
    assert stall["action"] == "rollback_and_fork"
    assert stall["restore_incumbent"] is True
    assert stall["fork_clean_session"] is True

    # Verification failure after incumbent triggers rollback + fork
    vfail = evaluate_checkpoint_ratchet_trigger(
        best_score=1108.0,
        observed_score=None,
        eval_passed=False,
        score_direction="lower_is_better",
    )
    assert vfail["action"] == "rollback_and_fork"
    assert vfail["reason"] == "verification_failed_after_incumbent"
