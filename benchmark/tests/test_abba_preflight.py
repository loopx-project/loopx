"""Unit and negative-case tests for unified 4-factor ABBA preflight gate."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
from typing import Any

import pytest

from benchmark.runtime.abba_preflight import (
    FORMAL_SLOT_ACTIVE_SECONDS_MIN,
    SCHEMA_VERSION,
    evaluate_abba_preflight,
    render_preflight_markdown,
    select_best_local_pro_slot,
)


def _pro_pool(
    *,
    a_used: int = 97,
    b_used: int = 1,
    c_used: int | None = 20,
    d_used: int = 100,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = [
        {
            "slot": "a",
            "status": "ok",
            "usage": {
                "plan_type": "pro",
                "rate_limit": {
                    "allowed": a_used < 100,
                    "limit_reached": a_used >= 100,
                    "primary_window": {"used_percent": a_used, "reset_at": 1798344524},
                },
            },
        },
        {
            "slot": "b",
            "status": "ok",
            "usage": {
                "plan_type": "free",
                "rate_limit": {
                    "allowed": True,
                    "limit_reached": False,
                    "primary_window": {"used_percent": b_used, "reset_at": 1799489955},
                },
            },
        },
        {
            "slot": "d",
            "status": "ok",
            "usage": {
                "plan_type": "pro",
                "rate_limit": {
                    "allowed": d_used < 100,
                    "limit_reached": d_used >= 100,
                    "primary_window": {"used_percent": d_used, "reset_at": 1798358079},
                },
            },
        },
    ]
    if c_used is None:
        rows.append({"slot": "c", "status": "unavailable"})
    else:
        rows.append(
            {
                "slot": "c",
                "status": "ok",
                "usage": {
                    "plan_type": "pro",
                    "rate_limit": {
                        "allowed": c_used < 100,
                        "limit_reached": c_used >= 100,
                        "primary_window": {"used_percent": c_used, "reset_at": 1798360000},
                    },
                },
            }
        )
    return rows


def _base_request(
    *,
    factor_name: str = "auto_fold",
    mode: str = "formal_8h",
    pool: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    ckpt_sha = "a" * 64
    tool_sha = "b" * 64
    base_cfg = {
        "auto_fold": False,
        "stride": 1,
        "session_retrieval": False,
        "turn_memory": False,
    }
    treat_cfg = dict(base_cfg)
    treat_cfg[factor_name] = 4 if factor_name == "stride" else True

    factor_params_by_name: dict[str, dict[str, Any]] = {
        "auto_fold": {
            "fold_watermark_tokens": 100_000,
            "resume_context_tokens": 124_000,
            "resume_tool_schema_sha256": tool_sha,
        },
        "stride": {
            "base_stride_turns": 1,
            "treatment_stride_turns": 4,
            "max_stride_turns": 16,
        },
        "session_retrieval": {
            "max_hit_chars": 240,
            "max_search_total_chars": 2400,
            "max_slice_chars": 4000,
        },
        "turn_memory": {
            "clone_private_memory_isolated": True,
            "baseline_memory_scope": "clone-a-memory",
            "treatment_memory_scope": "clone-b-memory",
        },
    }

    return {
        "campaign_id": f"pilot-{factor_name}",
        "factor_name": factor_name,
        "mode": mode,
        "checkpoint": {
            "checkpoint_sha256": ckpt_sha,
            "entity_archive_verified": True,
            "double_restore_score_match": True,
            "paired_eligible": True,
            "frozen_judge_digest": "c" * 64,
            "tool_schema_sha256": tool_sha,
            "visible_history_sha256": "d" * 64,
            "event_count": 49,
        },
        "baseline_arm": {
            "checkpoint_sha256": ckpt_sha,
            "model": "gpt-5.4",
            "reasoning_effort": "xhigh",
            "budget_policy": "active_8h_per_slot",
            "factor_config": base_cfg,
        },
        "treatment_arm": {
            "checkpoint_sha256": ckpt_sha,
            "model": "gpt-5.4",
            "reasoning_effort": "xhigh",
            "budget_policy": "active_8h_per_slot",
            "factor_config": treat_cfg,
        },
        "factor_params": factor_params_by_name[factor_name],
        "budget": {
            "slot_active_compute_seconds": FORMAL_SLOT_ACTIVE_SECONDS_MIN,
            "excludes_non_active_time": True,
        },
        "compute": {
            "compute_origin": "local_fixed_subscription",
            "desktop_unchanged": True,
        },
        "pool_observations": pool if pool is not None else _pro_pool(c_used=20),
    }


@pytest.mark.parametrize("factor", ["auto_fold", "stride", "session_retrieval", "turn_memory"])
def test_all_four_canonical_factors_pass_preflight_and_select_best_pro_slot(factor: str) -> None:
    req = _base_request(factor_name=factor, pool=_pro_pool(a_used=60, b_used=1, c_used=20, d_used=100))
    receipt = evaluate_abba_preflight(req)
    assert receipt["schema_version"] == SCHEMA_VERSION
    assert receipt["preflight_passed"] is True
    assert receipt["formal_claim_eligible"] is True
    assert receipt["execution_authority_granted"] is False
    assert receipt["launches_runs"] is False
    # Must select slot c (80% remaining pro), NOT slot b (99% free) and NOT slot a (40% pro).
    assert receipt["selected_pro_slot"] == "c"
    assert receipt["gates"]["local_subscription_pool"]["billing_usd"] == "unknown"
    assert receipt["gates"]["local_subscription_pool"]["remaining_tokens"] is None


def test_pool_selector_blocks_when_all_pro_slots_tight_and_never_falls_back_to_free_tier() -> None:
    # Mirrors real observed state: slot a=97% pro, slot b=1% free, slot c=unavailable, slot d=100% pro.
    tight_pool = _pro_pool(a_used=97, b_used=1, c_used=None, d_used=100)
    sel = select_best_local_pro_slot(tight_pool, min_remaining_pct=40.0)
    assert sel["selected_slot"] is None
    assert sel["best_observed_pro_slot"] == "a"
    assert sel["best_observed_pro_remaining_pct"] == pytest.approx(3.0)
    assert sel["headroom_sufficient"] is False
    assert sel["earliest_pro_reset_at"] == 1798344524

    receipt = evaluate_abba_preflight(_base_request(factor_name="auto_fold", pool=tight_pool))
    assert receipt["preflight_passed"] is False
    assert receipt["selected_pro_slot"] is None
    assert any("insufficient_pro_quota_headroom" in b for b in receipt["blockers"])


def test_auto_fold_blocks_below_watermark_and_tool_schema_pruning_drift() -> None:
    req = _base_request(factor_name="auto_fold")
    req["factor_params"]["resume_context_tokens"] = 82_000  # below 100k watermark
    req["factor_params"]["resume_tool_schema_sha256"] = "f" * 64  # drifted tool schema
    receipt = evaluate_abba_preflight(req)
    assert receipt["preflight_passed"] is False
    assert any("auto_fold_below_watermark" in b for b in receipt["blockers"])
    assert "tool_schema_drift_detected_before_auto_fold" in receipt["blockers"]


def test_factor_specific_negative_gates_for_stride_retrieval_and_turn_memory() -> None:
    # Stride identical to baseline
    s_req = _base_request(factor_name="stride")
    s_req["factor_params"]["treatment_stride_turns"] = 1
    s_rec = evaluate_abba_preflight(s_req)
    assert "stride_treatment_identical_to_baseline" in s_rec["blockers"]

    # Session retrieval exceeding M4 cap
    r_req = _base_request(factor_name="session_retrieval")
    r_req["factor_params"]["max_search_total_chars"] = 5000
    r_rec = evaluate_abba_preflight(r_req)
    assert any("retrieval_search_cap_exceeds_m4" in b for b in r_rec["blockers"])

    # Turn memory shared scope collision across arms
    m_req = _base_request(factor_name="turn_memory")
    m_req["factor_params"]["treatment_memory_scope"] = "clone-a-memory"
    m_rec = evaluate_abba_preflight(m_req)
    assert "turn_memory_cross_arm_scope_collision" in m_rec["blockers"]


def test_blocks_saturated_checkpoint_sub_8h_formal_budget_external_api_and_multi_factor() -> None:
    req = _base_request(factor_name="auto_fold")
    req["checkpoint"]["paired_eligible"] = False
    req["checkpoint"]["paired_ineligible_reason"] = "score_already_saturated"
    req["treatment_arm"]["factor_config"]["stride"] = 4  # second factor mutated!
    req["budget"]["slot_active_compute_seconds"] = 7200.0
    req["compute"]["compute_origin"] = "external_pay_per_token_api"
    req["compute"]["desktop_unchanged"] = False

    receipt = evaluate_abba_preflight(req)
    assert receipt["preflight_passed"] is False
    assert "checkpoint_not_paired_eligible:score_already_saturated" in receipt["blockers"]
    assert any("single_factor_violation" in b for b in receipt["blockers"])
    assert any("formal_slot_active_below_8h_floor" in b for b in receipt["blockers"])
    assert "forbidden_compute_origin:external_pay_per_token_api" in receipt["blockers"]
    assert "desktop_unchanged_not_true" in receipt["blockers"]


def test_cli_check_exit_codes_and_markdown_rendering(tmp_path: Path) -> None:
    pass_req = _base_request(factor_name="session_retrieval")
    pass_path = tmp_path / "pass.json"
    out_path = tmp_path / "receipt.json"
    pass_path.write_text(json.dumps(pass_req), encoding="utf-8")

    proc_ok = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.abba_preflight",
            "check",
            "--input",
            str(pass_path),
            "--format",
            "markdown",
            "--output-json",
            str(out_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_ok.returncode == 0
    assert "ABBA Preflight Receipt" in proc_ok.stdout
    emitted = json.loads(out_path.read_text(encoding="utf-8"))
    assert emitted["preflight_passed"] is True
    assert "execution_authority_granted=False" in render_preflight_markdown(emitted)

    # Tight pool must exit non-zero (fail-closed)
    fail_req = _base_request(factor_name="auto_fold", pool=_pro_pool(a_used=97, c_used=None, d_used=100))
    fail_path = tmp_path / "fail.json"
    fail_path.write_text(json.dumps(fail_req), encoding="utf-8")
    proc_fail = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.abba_preflight",
            "check",
            "--input",
            str(fail_path),
            "--format",
            "json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc_fail.returncode == 1
    fail_out = json.loads(proc_fail.stdout)
    assert fail_out["preflight_passed"] is False


def test_nested_bench_ckpt_metadata_pending_turn_and_unwired_runtime_binding_fail_closed() -> None:
    """Verify PR #12155 nested metadata, PR #12168 pending_turn, and PR #12102 runtime_binding guards."""
    tool_sha = "b" * 64
    judge_sha = "c" * 64
    req = _base_request(factor_name="auto_fold")
    # Provide hardening fields only inside PR #12155 nested manifest.point_metadata
    req["checkpoint"] = {
        "checkpoint_sha256": "a" * 64,
        "entity_archive_verified": True,
        "double_restore_score_match": True,
        "manifest": {
            "point_metadata": {
                "native_session": {"tool_schema_sha256": tool_sha},
                "score_receipt": {"frozen_judge_digest": judge_sha},
                "paired_eligibility": {
                    "paired_eligible": True,
                    "paired_ineligible_reason": None,
                    "score_polarity": "lower_is_better",
                },
            }
        },
    }
    req["factor_params"]["runtime_binding"] = {
        "worker_cli_runnable": True,
        "wiring_status": "live_wired_on_turn_cli",
    }
    ok_receipt = evaluate_abba_preflight(req)
    assert ok_receipt["preflight_passed"] is True
    assert ok_receipt["gates"]["checkpoint_qualification"]["score_polarity"] == "lower_is_better"
    assert ok_receipt["gates"]["factor_readiness"]["details"]["worker_cli_runnable"] is True

    # Nested saturated checkpoint + pending_benchmark_turn inventory failure must fail closed
    bad_ckpt = _base_request(factor_name="auto_fold")
    bad_ckpt["checkpoint"] = {
        "ok": False,
        "readiness_status": "verification_failed",
        "paired_eligible": False,
        "paired_ineligible_reason": "pending_benchmark_turn",
        "checkpoint_sha256": None,
        "entity_archive_verified": False,
        "double_restore_score_match": False,
    }
    bad_rec = evaluate_abba_preflight(bad_ckpt)
    assert bad_rec["preflight_passed"] is False
    assert "checkpoint_verification_failed:pending_benchmark_turn" in bad_rec["blockers"]

    # Unwired / always-on Core runtime bindings (e.g. stride or session_retrieval) must fail closed
    stride_req = _base_request(factor_name="stride")
    stride_req["factor_params"]["runtime_binding"] = {
        "worker_cli_runnable": False,
        "wiring_status": "always_on_in_core",
    }
    stride_rec = evaluate_abba_preflight(stride_req)
    assert stride_rec["preflight_passed"] is False
    assert "factor_runtime_not_worker_cli_runnable:always_on_in_core" in stride_rec["blockers"]

    sr_req = _base_request(factor_name="session_retrieval")
    sr_req["factor_params"]["wiring_status"] = "not_wired_on_turn_cli_path"
    sr_rec = evaluate_abba_preflight(sr_req)
    assert sr_rec["preflight_passed"] is False
    assert "factor_runtime_unwired:not_wired_on_turn_cli_path" in sr_rec["blockers"]


def test_stride_preflight_checks_arm_config_consistency_and_cap() -> None:
    # 1. Both arm config and factor_params agree on stride=4 (<=16) -> PASS.
    ok_req = _base_request(factor_name="stride")
    ok_rec = evaluate_abba_preflight(ok_req)
    assert ok_rec["preflight_passed"] is True
    assert ok_rec["launch_recommended"] is True

    # 2. Both arm config and factor_params set to 32 (>16) -> FAIL with stride_exceeds_max_cap:16.
    both_over = _base_request(factor_name="stride")
    both_over["treatment_arm"]["factor_config"]["stride"] = 32
    both_over["factor_params"]["treatment_stride_turns"] = 32
    over_rec = evaluate_abba_preflight(both_over)
    assert over_rec["preflight_passed"] is False
    assert "stride_exceeds_max_cap:16" in over_rec["blockers"]

    # 3. Arm config stride=32 while factor_params=4 -> MUST FAIL (both mismatch & cap exceeded).
    mismatch_over = _base_request(factor_name="stride")
    mismatch_over["treatment_arm"]["factor_config"]["stride"] = 32
    mismatch_over["factor_params"]["treatment_stride_turns"] = 4
    m_over_rec = evaluate_abba_preflight(mismatch_over)
    assert m_over_rec["preflight_passed"] is False
    assert m_over_rec["launch_recommended"] is False
    assert "stride_config_param_mismatch:treatment:32!=4" in m_over_rec["blockers"]
    assert "stride_exceeds_max_cap:16" in m_over_rec["blockers"]

    # 4. Arm config stride=8 while factor_params=4 (both under cap, but conflicting) -> MUST FAIL.
    mismatch_under = _base_request(factor_name="stride")
    mismatch_under["treatment_arm"]["factor_config"]["stride"] = 8
    mismatch_under["factor_params"]["treatment_stride_turns"] = 4
    m_under_rec = evaluate_abba_preflight(mismatch_under)
    assert m_under_rec["preflight_passed"] is False
    assert "stride_config_param_mismatch:treatment:8!=4" in m_under_rec["blockers"]


def test_formal_auto_fold_blocks_when_checkpoint_tool_schema_sha256_missing_or_invalid(
    tmp_path: Path,
) -> None:
    # 1. Formal auto_fold request with deleted checkpoint.tool_schema_sha256 MUST fail closed.
    missing_req = _base_request(factor_name="auto_fold")
    del missing_req["checkpoint"]["tool_schema_sha256"]
    missing_rec = evaluate_abba_preflight(missing_req)
    assert missing_rec["preflight_passed"] is False
    assert missing_rec["launch_recommended"] is False
    assert missing_rec["formal_claim_eligible"] is False
    assert "missing_or_invalid_checkpoint_tool_schema_sha256" in missing_rec["blockers"]

    # CLI check must exit non-zero for formal auto_fold missing sealed tool_schema_sha256.
    req_path = tmp_path / "missing-tool-sha.json"
    req_path.write_text(json.dumps(missing_req), encoding="utf-8")
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.abba_preflight",
            "check",
            "--input",
            str(req_path),
            "--format",
            "json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 1
    cli_out = json.loads(proc.stdout)
    assert cli_out["launch_recommended"] is False
    assert "missing_or_invalid_checkpoint_tool_schema_sha256" in cli_out["blockers"]

    # 2. Corrupted (non-hex64) checkpoint.tool_schema_sha256 MUST also fail closed on formal auto_fold.
    corrupt_req = _base_request(factor_name="auto_fold")
    corrupt_req["checkpoint"]["tool_schema_sha256"] = "not-a-valid-sha"
    corrupt_rec = evaluate_abba_preflight(corrupt_req)
    assert corrupt_rec["preflight_passed"] is False
    assert "missing_or_invalid_checkpoint_tool_schema_sha256" in corrupt_rec["blockers"]

    # 3. Diagnostic smoke mode remains permitted without sealed tool_schema_sha256 (formal_claim_eligible=False).
    diag_req = _base_request(factor_name="auto_fold", mode="diagnostic_smoke")
    del diag_req["checkpoint"]["tool_schema_sha256"]
    diag_rec = evaluate_abba_preflight(diag_req)
    assert diag_rec["preflight_passed"] is True
    assert diag_rec["formal_claim_eligible"] is False


def test_pro_slot_selection_rejects_missing_slot_out_of_range_used_pct_and_rounding_inflation(
    tmp_path: Path,
) -> None:
    # 1. Missing or blank slot identifier MUST NOT become eligible as synthetic "unknown".
    missing_slot_req = _base_request(factor_name="auto_fold")
    for row in missing_slot_req["pool_observations"]:
        if row.get("slot") == "c":
            del row["slot"]
    missing_rec = evaluate_abba_preflight(missing_slot_req)
    assert missing_rec["preflight_passed"] is False
    assert missing_rec["formal_claim_eligible"] is False
    assert missing_rec["selected_pro_slot"] is None
    assert any(
        item["slot"] == "unknown" and item["eligible_pro"] is False
        for item in missing_rec["gates"]["local_subscription_pool"]["inspected_slots"]
    )

    req_path = tmp_path / "missing-slot.json"
    req_path.write_text(json.dumps(missing_slot_req), encoding="utf-8")
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.abba_preflight",
            "check",
            "--input",
            str(req_path),
            "--format",
            "json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 1
    cli_out = json.loads(proc.stdout)
    assert cli_out["selected_pro_slot"] is None
    assert cli_out["formal_claim_eligible"] is False

    # 2. Out-of-range used_percent (<0 or >100) MUST be excluded (never inflated to >100% remaining).
    oob_pool = [
        {
            "slot": "neg",
            "status": "ok",
            "usage": {
                "plan_type": "pro",
                "rate_limit": {
                    "allowed": True,
                    "limit_reached": False,
                    "primary_window": {"used_percent": -10.0, "reset_at": 1798360000},
                },
            },
        },
        {
            "slot": "over",
            "status": "ok",
            "usage": {
                "plan_type": "pro",
                "rate_limit": {
                    "allowed": True,
                    "limit_reached": False,
                    "primary_window": {"used_percent": 120.0, "reset_at": 1798360000},
                },
            },
        },
    ]
    oob_res = select_best_local_pro_slot(oob_pool, min_remaining_pct=40.0)
    assert oob_res["selected_slot"] is None
    assert oob_res["headroom_sufficient"] is False
    assert all(item["eligible_pro"] is False and item["remaining_pct"] is None for item in oob_res["inspected_slots"])

    # 3. Unrounded threshold comparison: 39.996% MUST fail >= 40.0% even though round(..., 2) == 40.0; 40.0% passes.
    edge_pool = [
        {
            "slot": "edge_below",
            "status": "ok",
            "usage": {
                "plan_type": "pro",
                "rate_limit": {
                    "allowed": True,
                    "limit_reached": False,
                    "primary_window": {"used_percent": 60.004, "reset_at": 1798360000},
                },
            },
        }
    ]
    below_res = select_best_local_pro_slot(edge_pool, min_remaining_pct=40.0)
    assert below_res["selected_slot"] is None
    assert below_res["headroom_sufficient"] is False
    assert below_res["best_observed_pro_slot"] == "edge_below"

    exact_pool = [
        {
            "slot": "edge_exact",
            "status": "ok",
            "usage": {
                "plan_type": "pro",
                "rate_limit": {
                    "allowed": True,
                    "limit_reached": False,
                    "primary_window": {"used_percent": 60.0, "reset_at": 1798360000},
                },
            },
        }
    ]
    exact_res = select_best_local_pro_slot(exact_pool, min_remaining_pct=40.0)
    assert exact_res["selected_slot"] == "edge_exact"
    assert exact_res["headroom_sufficient"] is True

    # 4. Invalid min_remaining_pct (bool, negative, >100, NaN) raises ValueError fail-closed.
    for bad_pct in (True, False, -5.0, 105.0, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="min_remaining_pct"):
            select_best_local_pro_slot(exact_pool, min_remaining_pct=bad_pct)  # type: ignore[arg-type]

    # 5. Explicit invalid max_stride_turns (0, -4, True) fails closed with invalid_max_stride_turns
    #    instead of silently falling back to DEFAULT_MAX_STRIDE_TURNS.
    for bad_max in (0, -4, True, "bad"):
        req = _base_request(factor_name="stride")
        req["factor_params"]["max_stride_turns"] = bad_max
        out = evaluate_abba_preflight(req)
        assert out["preflight_passed"] is False
        assert out["formal_claim_eligible"] is False
        assert "invalid_max_stride_turns" in out["blockers"]
