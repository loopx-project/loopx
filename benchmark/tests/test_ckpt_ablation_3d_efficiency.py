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


@pytest.mark.parametrize(
    "field,limit,axis",
    [
        ("control_plane_seconds", 360, "wall_clock_control_plane_tax"),
        ("control_plane_tool_steps", 3, "loopx_cli_tool_step_tax"),
        ("control_plane_token_steps", 400_000, "loopx_cli_context_token_steps_tax"),
    ],
)
@pytest.mark.parametrize("index", [0, 1, 2, 3])
def test_one_slot_at_limit_cannot_be_diluted_by_its_partner(index, field, limit, axis):
    study = _study()
    row = study["slot_results"][index]
    row[field] = limit
    summary = summarize_ablation_results(**study)
    assert summary["schedule_complete"]
    assert summary["abba_pairs"][0]["abba_paired_net_gain"] == 23.5
    arm = summary["arms"][row["arm_id"]]
    tools = arm["tool_call_efficiency"]
    context = arm["context_occupancy_efficiency"]
    assert arm["control_plane_overhead_ratio"] < 0.05
    assert tools["control_plane_tool_step_ratio"] < 0.05
    assert context["control_plane_token_steps_share"] < 0.05
    assert not summary["all_arms_three_dim_control_plane_verified"]
    assert summary["all_arms_control_plane_under_5pct"] is (field != "control_plane_seconds")
    assert tools["control_plane_tool_step_under_5pct"] is (field != "control_plane_tool_steps")
    assert context["control_plane_context_under_5pct"] is (field != "control_plane_token_steps")
    assert arm["three_dim_overhead_status"] == "fail"
    assert arm["over_limit_slots"] == {axis: [row["slot_index"]]}
    assert f"{axis} at slots {row['slot_index']}" in render_ablation_markdown(summary)
    row[field] = limit - 1
    assert summarize_ablation_results(**study)["all_arms_three_dim_control_plane_verified"]


def test_unknown_cost_does_not_hide_a_known_breach_or_imply_zero():
    study = _study()
    first, second = study["slot_results"][1:3]
    del first["control_plane_tool_steps"]
    second["control_plane_tool_steps"] = 4
    arm = summarize_ablation_results(**study)["arms"]["arm1_auto_fold"]
    assert arm["three_dim_overhead_status"] == "fail"
    assert arm["tool_call_efficiency"]["control_plane_tool_step_ratio"] is None
    assert arm["tool_call_efficiency"]["control_plane_tool_step_under_5pct"] is False
    assert arm["unmeasured_control_plane_boundaries"] == ["loopx_cli_tool_step_tax"]
    assert arm["over_limit_slots"] == {"loopx_cli_tool_step_tax": [second["slot_index"]]}


def test_reverse_repeats_use_plan_indices_and_unrounded_token_counts():
    study = _study()
    plan = build_abba_schedule(
        checkpoint_sha256="a" * 64,
        arm_ids=("arm0_baseline", "arm1_auto_fold"),
        slot_budget=SlotBudgetPolicy(),
        blocks=2,
        reverse_order=True,
    )
    # Both adjacent counts render as 5%. Only the exact boundary fails.
    n = 10**17
    rows = [
        dict(study["slot_results"][0], **slot, cumulative_token_steps=20 * n,
             control_plane_token_steps=n - 1)
        for slot in plan["slots"]
    ]
    study.update(plan=plan, slot_results=rows)
    assert summarize_ablation_results(**study)["all_arms_three_dim_control_plane_verified"]
    for index in (0, 7):
        rows[index]["control_plane_token_steps"] = n
    summary = summarize_ablation_results(**study)
    assert len(summary["abba_pairs"]) == 2
    assert not summary["all_arms_three_dim_control_plane_verified"]
    assert summary["arms"]["arm1_auto_fold"]["over_limit_slots"] == {
        "loopx_cli_context_token_steps_tax": [1, 8]
    }
