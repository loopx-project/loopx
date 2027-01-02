"""Synthetic paired slots for the checkpoint reporting contract."""

import pytest

from benchmark.runtime.ckpt_ablation import (
    SlotBudgetPolicy,
    build_abba_schedule,
    render_ablation_markdown,
    summarize_ablation_results,
)


def _study():
    plan = build_abba_schedule(
        checkpoint_sha256="a" * 64,
        arm_ids=("arm0_baseline", "arm1_auto_fold"),
        slot_budget=SlotBudgetPolicy(),
    )
    slots = [
        dict(
            slot,
            driver_kind="local_subscription_driver",
            driver_name="test_driver",
            peak_score=score,
            final_score=score,
            control_plane_seconds=100,
            total_wall_seconds=10_000,
            active_compute_seconds=7200,
            paused_quota_wait_seconds=2800,
            control_plane_coverage_mode="full_control_plane_cli",
            total_tool_steps=60,
            control_plane_tool_steps=2,
            cumulative_token_steps=8_000_000,
            control_plane_token_steps=160_000,
            cached_input_tokens=700_000,
            uncached_input_tokens=300_000,
            cold_prefill_tokens=45_000,
        )
        for slot, score in zip(plan["slots"], [1096, 1069, 1080, 1100], strict=True)
    ]
    return dict(
        plan=plan,
        checkpoint_info=dict(task_id="synthetic", stage="mid_plateau", score=1108),
        slot_results=slots,
        evidence_tier="long_horizon_real_subscription",
        score_direction="lower_is_better",
    )


def test_direction_and_weighted_costs():
    study = _study()
    study["slot_results"][1]["total_tool_steps"] = 120
    summary = summarize_ablation_results(**study)
    assert summary["all_arms_three_dim_control_plane_verified"]
    assert summary["abba_pairs"][0]["abba_paired_net_gain"] == 23.5
    arm = summary["arms"]["arm1_auto_fold"]
    assert arm["mean_peak_post_ckpt_delta"] == 33.5
    assert arm["tool_call_efficiency"]["tool_steps_per_score_gain"] == pytest.approx(
        180 / 67
    )
    assert arm["tool_call_efficiency"][
        "control_plane_tool_step_ratio"
    ] == pytest.approx(4 / 180)
    assert arm["cache_and_prefill_efficiency"]["cold_prefill_ratio"] == 0.15
    assert arm["cache_and_prefill_efficiency"]["cache_hit_rate"] == 0.7
    assert arm["billing_usd"] == "unknown"
    study["score_direction"] = "higher_is_better"
    assert (
        summarize_ablation_results(**study)["counterexamples"][0][
            "abba_paired_net_gain"
        ]
        == -23.5
    )


@pytest.mark.parametrize(
    "field,value",
    [
        ("control_plane_seconds", 360),
        ("control_plane_tool_steps", 3),
        ("control_plane_token_steps", 400_000),
    ],
)
def test_exactly_five_percent_fails_each_axis_excluding_quota_wait(field, value):
    study = _study()
    for row in study["slot_results"][1:3]:
        row[field] = value
    summary = summarize_ablation_results(**study)
    assert not summary["all_arms_three_dim_control_plane_verified"]
    assert summary["arms"]["arm1_auto_fold"]["three_dim_overhead_status"] == "fail"


@pytest.mark.parametrize(
    "field",
    [
        "control_plane_seconds",
        "total_wall_seconds",
        "control_plane_tool_steps",
        "total_tool_steps",
        "control_plane_token_steps",
        "cumulative_token_steps",
    ],
)
def test_missing_one_slot_metric_never_means_zero(field):
    study = _study()
    del study["slot_results"][1][field]
    summary = summarize_ablation_results(**study)
    assert not summary["all_arms_three_dim_control_plane_verified"]
    arm = summary["arms"]["arm1_auto_fold"]
    assert arm["three_dim_overhead_status"] == "incomplete_full_cli_metrics"
    assert arm["unmeasured_control_plane_boundaries"]
    assert "n/a" in render_ablation_markdown(summary)


@pytest.mark.parametrize(
    "field,value",
    [
        ("active_compute_seconds", 0),
        ("total_tool_steps", 0),
        ("cumulative_token_steps", 0),
        ("control_plane_token_steps", -1),
        ("control_plane_seconds", float("nan")),
        ("control_plane_tool_steps", False),
        ("paused_quota_wait_seconds", 9999),
    ],
)
def test_invalid_measurement_blocks_certification(field, value):
    study = _study()
    study["slot_results"][1][field] = value
    assert not summarize_ablation_results(**study)[
        "all_arms_three_dim_control_plane_verified"
    ]


def test_weakest_coverage_and_incomplete_schedule():
    study = _study()
    rows = study["slot_results"]
    del rows[1]["control_plane_coverage_mode"]
    summary = summarize_ablation_results(**study)
    assert summary["all_arms_control_plane_under_5pct"]
    assert not summary["all_arms_three_dim_control_plane_verified"]
    arm = summary["arms"]["arm1_auto_fold"]
    assert arm["three_dim_overhead_status"] == "partial_wrapper_only"
    assert arm["tool_call_efficiency"]["control_plane_tool_step_ratio"] is None
    rows[1]["control_plane_coverage_mode"] = "unmeasured"
    assert not summarize_ablation_results(**study)["all_arms_control_plane_under_5pct"]
    rows[1] = rows[2]
    assert not summarize_ablation_results(**study)[
        "all_arms_three_dim_control_plane_verified"
    ]
    assert not summarize_ablation_results(**study)["abba_pairs"]
    rows.clear()
    assert not summarize_ablation_results(**study)[
        "all_arms_three_dim_control_plane_verified"
    ]


@pytest.mark.parametrize("active", [7199, None, 0, True, float("nan")])
def test_each_real_slot_must_meet_its_own_budget(active):
    study = _study()
    short, long = study["slot_results"][1:3]
    long.update(total_wall_seconds=20000, active_compute_seconds=14400)
    if active is None:
        del short["active_compute_seconds"]  # Wall minus pause still includes evaluation.
    else:
        short["active_compute_seconds"] = active
    summary = summarize_ablation_results(**study)
    assert not summary["schedule_complete"]
    assert not summary["abba_pairs"]
    assert not summary["all_arms_three_dim_control_plane_verified"]
    assert summary["arms"]["arm1_auto_fold"]["slot_count"] == 2
    assert "Schedule complete**: `False`" in render_ablation_markdown(summary)


def test_only_matching_slots_can_form_a_pair():
    study = _study()
    study["slot_results"][1]["arm_id"] = "arm0_baseline"
    summary = summarize_ablation_results(**study)
    assert not summary["schedule_complete"]
    assert not summary["abba_pairs"]


def _formal_study(tmp_path):
    from benchmark.runtime.active_clock_ledger import ActiveClockLedger

    study = _study()
    plan = study["plan"] = build_abba_schedule(
        checkpoint_sha256="a" * 64, arm_ids=("arm0_baseline", "arm1_auto_fold"),
        slot_budget=SlotBudgetPolicy(active_compute_seconds=28800), score_direction="lower_is_better",
    )
    study["checkpoint_info"]["checkpoint_sha256"] = plan["checkpoint_sha256"]
    for row in study["slot_results"]:
        i = row["slot_index"]
        clock = ActiveClockLedger.open(tmp_path / f"{i}.jsonl")
        clock.append_interval("active_compute", 0, 28800)
        clock.append_interval("quota_wait", 28800, 31600)
        clock.append_interval("control_plane", 31600, 31700)
        clock.append_interval("judge_scoring", 31700, 31800)
        row["active_clock"] = clock.summarize()
        row.update(active_compute_seconds=28800.0, control_plane_seconds=100.0)
        row.update(total_wall_seconds=31800, restored_score_verified=True, status="finished",
                   checkpoint_sha256=plan["checkpoint_sha256"], plan_sha256=plan["plan_sha256"],
                   provider="local_gpt_codex_subscription_pool", model="fixture", effort="high",
                   fold_receipts=[])
        if row["abba_position"].startswith("B"):
            row["fold_receipts"].append(dict(
                schema_version="loopx_semantic_unit_fold_swap_v0",
                operator="FoldToReceipt", status="committed", trust_level="tool",
                receipt_sha256=str(i) * 64, reclaim_bounds=dict(
                    before_turn_id=f"turn-{i}", context_tokens=750, context_window=1000,
                    native_session_sha256="b" * 64, native_input_sha256="c" * 64,
                ),
            ))
    return study


def test_formal_pairs_need_four_independent_verified_slots(tmp_path):
    study = _formal_study(tmp_path)
    summary = summarize_ablation_results(**study)
    assert summary["all_pairs_formal_eligible"]
    assert summary["abba_pairs"][0]["abba_paired_net_gain"] == 23.5
    assert "Formal ABBA eligible**: `True`" in render_ablation_markdown(summary)
    assert not summarize_ablation_results(**_study())["all_pairs_formal_eligible"]
    rows = study["slot_results"]
    for invalid in (rows[:-1], rows[:-1] + [rows[0]], rows + [rows[0]]):
        result = summarize_ablation_results(**{**study, "slot_results": invalid})
        assert not result["all_pairs_formal_eligible"]
        assert not result["abba_pairs"]


@pytest.mark.parametrize("change", [
    {"active_clock": None}, {"active_compute_seconds": 28799.9999}, {"unsplit_retry_count": 1},
    {"retry_splitting_verified": False}, {"active_compute_verified": 1},
    {"active_budget_met": False}, {"excluded_judge_seconds": 500},
    {"plan_sha256": "f" * 64}, {"checkpoint_sha256": "d" * 64},
    {"restored_score_verified": 1}, {"model": "other"}, {"provider": "other"},
    {"effort": "low"}, {"restore_mode": "attached"}, {"control_plane_tool_steps": 3}, {"control_plane_token_steps": None},
    {"fold_receipts": []}, {"fold_receipts": [{"operator": "EpochReset"}]},
])
def test_invalid_formal_evidence_keeps_diagnostic_observations(tmp_path, change):
    study = _formal_study(tmp_path)
    study["slot_results"][1].update(change)
    result = summarize_ablation_results(**study)
    assert not result["all_pairs_formal_eligible"]
    assert len(result["slots"]) == 4
    assert result["formal_exclusions"]


def test_activation_requires_an_applied_anchored_fold_and_clean_baseline(tmp_path):
    study = _formal_study(tmp_path)
    a, b, b2, _ = study["slot_results"]
    receipt = b["fold_receipts"][0]
    for edit in (dict(schema_version="semantic_unit_fold_swap_v0"), dict(operator="EpochReset"),
                 dict(status="pending"), dict(trust_level="model"), dict(reverted_before_turn_id="t"),
                 dict(reclaim_bounds={}), dict(replayed=True), dict(receipt_sha256="bad"),
                 dict(reclaim_bounds={**receipt["reclaim_bounds"], "context_tokens": 749})):
        b["fold_receipts"] = [{**receipt, **edit}]
        assert not summarize_ablation_results(**study)["all_pairs_formal_eligible"]
    b["fold_receipts"] = [receipt]
    a["fold_receipts"] = [receipt]
    assert not summarize_ablation_results(**study)["all_pairs_formal_eligible"]
    a["fold_receipts"] = []
    b2["fold_receipts"] = [receipt]
    assert not summarize_ablation_results(**study)["all_pairs_formal_eligible"]


def test_formal_plan_and_checkpoint_must_agree(tmp_path):
    study = _formal_study(tmp_path)
    clock = study["slot_results"][0]["active_clock"]
    clock["open_span_active"] = True
    assert "unverified_active_time" in summarize_ablation_results(**study)["formal_exclusions"]
    clock["open_span_active"] = False
    info = study["checkpoint_info"]
    info["paired_eligible"] = False
    with pytest.raises(ValueError, match="checkpoint_paired_ineligible"):
        summarize_ablation_results(**study)
    info.update(paired_eligible=True, higher_is_better=True)
    with pytest.raises(ValueError, match="metric_direction_conflict"):
        summarize_ablation_results(**study)
    info["higher_is_better"] = False
    study["plan"]["slots"][1]["switches"]["cli_fold_mode"] = "off"
    assert "plan_mismatch" in summarize_ablation_results(**study)["formal_exclusions"]


def test_budget_policy():
    with pytest.raises(ValueError, match="long_horizon_slot_budget_too_short"):
        SlotBudgetPolicy(active_compute_seconds=1800).validate_for_evidence_tier(
            "long_horizon_real_subscription"
        )
    SlotBudgetPolicy(
        active_compute_seconds=1800, allow_short_slot_diagnostic=True
    ).validate_for_evidence_tier("long_horizon_real_subscription")
    with pytest.raises(ValueError, match="exclude_quota_wait_from_budget"):
        SlotBudgetPolicy(exclude_quota_wait_from_budget=False)
    with pytest.raises(ValueError, match="retry_on_quota_exhausted"):
        SlotBudgetPolicy(retry_on_quota_exhausted_without_consuming_turn=False)


def test_plan_binds_lower_score_direction_and_smoke_cannot_certify():
    study = _study()
    plan = build_abba_schedule(
        checkpoint_sha256="a" * 64,
        arm_ids=("arm0_baseline", "arm1_auto_fold"),
        slot_budget=SlotBudgetPolicy(),
        score_direction="lower_is_better",
    )
    assert plan["plan_sha256"] != study["plan"]["plan_sha256"]
    study.update(plan=plan, evidence_tier="deterministic_smoke")
    assert not summarize_ablation_results(**study)["all_arms_three_dim_control_plane_verified"]
    study["score_direction"] = "higher_is_better"
    with pytest.raises(ValueError, match="score_direction"):
        summarize_ablation_results(**study)


@pytest.mark.parametrize("treatment", ["arm1_auto_fold", "arm3a_stride_only"])
def test_counterbalanced_replication_retains_baseline_and_signed_gain(treatment):
    args = dict(
        checkpoint_sha256="a" * 64,
        arm_ids=("arm0_baseline", treatment),
        slot_budget=SlotBudgetPolicy(),
        score_direction="lower_is_better",
    )
    forward = build_abba_schedule(**args)
    assert forward == build_abba_schedule(**args, reverse_order=False)
    assert [s["abba_position"] for s in forward["slots"]] == ["A1", "B1", "B2", "A2"]
    with pytest.raises(ValueError, match="reverse_order"):
        build_abba_schedule(**args, reverse_order="false")
    reverse = build_abba_schedule(**args, reverse_order=True)
    assert reverse["plan_sha256"] != forward["plan_sha256"]
    assert [s["abba_position"] for s in reverse["slots"]] == ["B1", "A1", "A2", "B2"]
    assert [s["arm_id"] for s in reverse["slots"]] == [
        treatment, "arm0_baseline", "arm0_baseline", treatment,
    ]
    study = _study()
    samples = {s["abba_position"]: s for s in study["slot_results"]}
    study["plan"] = reverse
    study["slot_results"] = [
        {**samples[s["abba_position"]], **s} for s in reverse["slots"]
    ]
    summary = summarize_ablation_results(**study)
    assert summary["schedule_complete"]
    assert summary["abba_pairs"][0]["abba_paired_net_gain"] == 23.5


def test_retry_evidence_from_active_clock_controls_pair_eligibility(tmp_path):
    from benchmark.runtime.active_clock_ledger import ActiveClockLedger

    study = _study()
    slot = study["slot_results"][1]
    for retries in (0, 1):
        path = tmp_path / f"ledger-{retries}.jsonl"
        ledger = ActiveClockLedger.open(path)
        ledger.append_interval("active_compute", 0, 7200, unsplit_retry_count=retries)
        ledger.append_interval("quota_wait", 7200, 10000)
        clock = ActiveClockLedger.open(path).summarize(min_active_compute_seconds=7200)
        slot.update(clock)
        assert slot["active_compute_seconds"] == 7200
        summary = summarize_ablation_results(**study)
        assert summary["schedule_complete"] is (retries == 0)
        assert len(summary["abba_pairs"]) == 1 - retries
