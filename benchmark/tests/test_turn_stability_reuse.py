"""Tests for ux-ts LoopX Turn stability audit, outer-controller recovery reuse, and paired version comparison."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from benchmark.runtime.turn_stability_reuse import (
    SCHEMA_VERSION,
    audit_product_turn_stability,
    compare_product_version_pair,
    evaluate_turn_resume_recovery,
    render_turn_stability_audit_markdown,
)
from loopx.control_plane.turn_driver.host_failure import build_host_failure_record
from loopx.public_safe_text import TEXT_OWNER_CATEGORIES, classify_private_text

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_audit_current_head_classifies_all_four_ux_ts_prs() -> None:
    report = audit_product_turn_stability(REPO_ROOT, "HEAD")
    assert report["schema_version"] == SCHEMA_VERSION
    assert report["summary_counts"]["total_audited"] == 4
    assert report["summary_counts"]["present_in_revision"] == 4
    assert report["summary_counts"]["shared_auto_on_pin_bump"] == 1
    assert report["summary_counts"]["shared_partial_needs_bridge"] == 1
    assert report["summary_counts"]["managed_only"] == 2
    assert report["benchmark_call_path"]["turn_resume_calls_product_run_once"] is True

    by_pr = {item["pr_ref"]: item for item in report["features"]}
    assert by_pr["#12196"]["reuse_category"] == "shared_product_auto_on_pin_bump"
    assert by_pr["#12183"]["reuse_category"] == "shared_partial_requires_outer_backoff_bridge"
    assert by_pr["#12192"]["reuse_category"] == "managed_only_not_for_blind_replay"
    assert by_pr["#12191"]["reuse_category"] == "managed_only_steward_startup"

    md = render_turn_stability_audit_markdown(report)
    assert "#12196" in md and "#12183" in md and "#12192" in md and "#12191" in md
    assert classify_private_text(json.dumps(report), categories=TEXT_OWNER_CATEGORIES) is None
    assert classify_private_text(md, categories=TEXT_OWNER_CATEGORIES) is None


def test_recovery_reuses_quota_reset_backoff_and_transient_interrupt_resume() -> None:
    # 1. Quota exhausted with #12183 raw quota_reset_seconds hint holds for cooldown (not 15s tight loop!)
    quota_exec = {
        "result_kind": "host_failure",
        "error_code": "quota_exhausted",
        "quota_reset_seconds": 420,
        "resume_turn_key": "sha256:turn-quota-1",
        "quota_slot_spend_count": 0,
        "settlement_result": None,
        "effects": {"state_written": False, "quota_spent": False},
        "host_failure": build_host_failure_record("quota_exhausted", attempt=1),
    }
    q_hold = evaluate_turn_resume_recovery(quota_exec, pending_resume_turn_key="sha256:turn-quota-1")
    assert q_hold["decision"] == "hold_quota_cooldown"
    assert q_hold["allow_resume"] is False
    assert q_hold["backoff_seconds"] == 420
    assert q_hold["backoff_source"] == "quota_reset_seconds_exact"
    assert q_hold["outer_scheduler_authority_preserved"] is True

    # Once cooldown elapses, same-turn resume is permitted via TS explicit_host_failure_retry_available
    q_resume = evaluate_turn_resume_recovery(
        quota_exec,
        pending_resume_turn_key="sha256:turn-quota-1",
        quota_cooldown_elapsed=True,
    )
    assert q_resume["decision"] == "resume_same_turn_after_cooldown"
    assert q_resume["allow_resume"] is True
    assert q_resume["backoff_seconds"] == 0

    # 2. Quota hint clamping preserves outer cooldown floor/ceiling
    tiny_hint = {**quota_exec, "quota_reset_seconds": 5}
    q_clamped = evaluate_turn_resume_recovery(tiny_hint, min_quota_cooldown_seconds=60)
    assert q_clamped["decision"] == "hold_quota_cooldown"
    assert q_clamped["backoff_seconds"] == 60
    assert q_clamped["backoff_source"] == "quota_reset_seconds_clamped"

    # 3. Interrupt / transport_lost resumes same turn with product TS retry backoff
    net_exec = {
        "result_kind": "host_failure",
        "resume_turn_key": "sha256:turn-net-1",
        "quota_slot_spend_count": 0,
        "settlement_result": None,
        "effects": {"state_written": False, "quota_spent": False},
        "host_failure": build_host_failure_record("transport_lost", attempt=1),
    }
    n_dec = evaluate_turn_resume_recovery(net_exec, pending_resume_turn_key="sha256:turn-net-1")
    assert n_dec["decision"] == "resume_same_turn_after_backoff"
    assert n_dec["allow_resume"] is True
    assert n_dec["backoff_source"] == "product_host_failure_retry_policy"
    assert isinstance(n_dec["backoff_seconds"], int) and n_dec["backoff_seconds"] >= 1


def test_recovery_blocks_unknown_outcomes_duplicate_spend_and_unrepaired_legacy_failures() -> None:
    # 1. Unknown host failure MUST NOT auto-replay (even though Managed #12192 allows built-in supersede!)
    unknown_exec = {
        "result_kind": "host_failure",
        "resume_turn_key": "sha256:turn-unk-1",
        "quota_slot_spend_count": 0,
        "settlement_result": None,
        "effects": {"state_written": False, "quota_spent": False},
        "host_failure": build_host_failure_record("unknown", attempt=1),
    }
    u_dec = evaluate_turn_resume_recovery(unknown_exec)
    assert u_dec["decision"] == "hold_unknown_outcome"
    assert u_dec["allow_resume"] is False

    # 2. Duplicate spend / already settled / state written -> strictly rejected
    spent_exec = {
        "result_kind": "host_failure",
        "resume_turn_key": "sha256:turn-spent-1",
        "quota_slot_spend_count": 1,
        "settlement_result": {"ok": True},
        "effects": {"state_written": True, "quota_spent": True},
        "host_failure": build_host_failure_record("transport_lost", attempt=1),
    }
    s_dec = evaluate_turn_resume_recovery(spent_exec)
    assert s_dec["decision"] == "reject_duplicate_replay"
    assert s_dec["allow_resume"] is False
    assert set(s_dec["guard_reasons"]) == {
        "quota_slot_already_spent",
        "settlement_already_recorded",
        "state_already_written",
    }

    # 3. Mismatched resume_turn_key rejected as duplicate/wrong-lineage replay
    mismatch_dec = evaluate_turn_resume_recovery(
        {
            "result_kind": "host_failure",
            "resume_turn_key": "sha256:turn-b",
            "quota_slot_spend_count": 0,
            "settlement_result": None,
            "effects": {"state_written": False},
            "host_failure": build_host_failure_record("transport_lost", attempt=1),
        },
        pending_resume_turn_key="sha256:turn-a",
    )
    assert mismatch_dec["decision"] == "reject_duplicate_replay"
    assert "resume_turn_key_mismatch" in mismatch_dec["guard_reasons"]

    # 4. Legacy failure recovery (session_missing at attempt=1): TS owner marks auto=False, explicit=True ->
    # held without explicit repair, allowed ONLY with explicit_repair_authorized=True + 64-hex source_state_sha256
    missing_session_exec = {
        "result_kind": "host_failure",
        "resume_turn_key": "sha256:turn-session-1",
        "quota_slot_spend_count": 0,
        "settlement_result": None,
        "effects": {"state_written": False},
        "host_failure": build_host_failure_record("session_missing", attempt=1),
    }
    s_hold = evaluate_turn_resume_recovery(missing_session_exec)
    assert s_hold["decision"] == "hold_explicit_repair_only"
    assert s_hold["allow_resume"] is False

    s_repair = evaluate_turn_resume_recovery(
        missing_session_exec,
        explicit_repair_authorized=True,
        source_state_sha256="a" * 64,
    )
    assert s_repair["decision"] == "resume_same_turn_explicit_repair"
    assert s_repair["allow_resume"] is True

    # 5. Exhausted executor_timeout (attempt=2 >= max_attempts=2) & output_budget_exhausted stay non-retryable
    exhausted_exec = {
        "result_kind": "host_failure",
        "resume_turn_key": "sha256:turn-timeout-2",
        "quota_slot_spend_count": 0,
        "settlement_result": None,
        "effects": {"state_written": False},
        "host_failure": build_host_failure_record("executor_timeout", attempt=2),
    }
    ex_hold = evaluate_turn_resume_recovery(exhausted_exec, explicit_repair_authorized=True, source_state_sha256="a" * 64)
    assert ex_hold["decision"] == "hold_non_retryable"
    assert ex_hold["allow_resume"] is False

    budget_exec = {
        "result_kind": "host_failure",
        "resume_turn_key": "sha256:turn-budget-1",
        "quota_slot_spend_count": 0,
        "settlement_result": None,
        "effects": {"state_written": False},
        "host_failure": build_host_failure_record("output_budget_exhausted", attempt=1),
    }
    b_hold = evaluate_turn_resume_recovery(budget_exec, explicit_repair_authorized=True, source_state_sha256="b" * 64)
    assert b_hold["decision"] == "hold_non_retryable"
    assert b_hold["allow_resume"] is False


def test_paired_product_version_comparison_preserves_unknown_and_enforces_invariants(tmp_path: Path) -> None:
    base_spec = {
        "product_revision": "b80b6aab6f40",
        "checkpoint_sha256": "c" * 64,
        "benchmark_id": "vliw_kernel_optimization",
        "model": "gpt-pro-fixed",
        "reasoning_effort": "xhigh",
        "active_budget_seconds": 28800,
        "frozen_judge_digest": "d" * 64,
        "control_arm_preserved": True,
        "explicit_off_preserved": True,
        "c6_c7_dependency_preserved": True,
        "metrics": {},
        "resource_cost": {"billing_usd": "unknown"},
    }
    cand_spec = {**base_spec, "product_revision": "3ab88b212bb7"}

    # Unmeasured live gains must remain explicitly "unknown"
    unmeasured = compare_product_version_pair(base_spec, cand_spec)
    assert unmeasured["comparable"] is True
    assert unmeasured["live_gain_verdict"] == "unknown_unmeasured"
    assert unmeasured["unknown_metric_count"] == 6
    assert unmeasured["resource_cost"]["billing_usd"] == "unknown"
    assert all(m["status"] == "unknown" and m["delta"] is None for m in unmeasured["metrics"].values())

    # Measured pair computes exact deltas across all 6 numeric metrics + resource cost
    b_meas = {
        **base_spec,
        "metrics": {
            "control_plane_wall_seconds": 42.0,
            "time_to_first_valid_output_seconds": 180.0,
            "effective_solving_ratio": 0.94,
            "recovery_success_rate": 0.75,
            "valid_candidate_count": 4,
            "final_score": 1108.0,
        },
        "resource_cost": {"total_tokens": 1000000, "prompt_cache_hit_ratio": 0.96},
    }
    c_meas = {
        **cand_spec,
        "metrics": {
            "control_plane_wall_seconds": 28.0,
            "time_to_first_valid_output_seconds": 140.0,
            "effective_solving_ratio": 0.97,
            "recovery_success_rate": 1.0,
            "valid_candidate_count": 5,
            "final_score": 1108.0,
        },
        "resource_cost": {"total_tokens": 980000, "prompt_cache_hit_ratio": 0.97},
    }
    measured = compare_product_version_pair(b_meas, c_meas)
    assert measured["comparable"] is True
    assert measured["live_gain_verdict"] == "fully_measured"
    assert measured["metrics"]["control_plane_wall_seconds"]["status"] == "improved"
    assert measured["metrics"]["control_plane_wall_seconds"]["delta"] == -14.0
    assert measured["metrics"]["recovery_success_rate"]["status"] == "improved"
    assert measured["metrics"]["final_score"]["status"] == "flat"
    assert measured["resource_cost"]["billing_usd"] == "unknown"

    # Violating C6->C7 dependency or checkpoint parity fails closed via CLI exit 2
    bad_cand = {**cand_spec, "c6_c7_dependency_preserved": False}
    b_file = tmp_path / "base.json"
    c_file = tmp_path / "bad_cand.json"
    b_file.write_text(json.dumps(base_spec), encoding="utf-8")
    c_file.write_text(json.dumps(bad_cand), encoding="utf-8")
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT)
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.turn_stability_reuse",
            "compare",
            "--baseline",
            str(b_file),
            "--candidate",
            str(c_file),
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert proc.returncode == 2
    parsed = json.loads(proc.stdout)
    assert parsed["comparable"] is False
    assert "isolation_guard_failed:c6_c7_dependency_preserved" in parsed["comparability_violations"]
