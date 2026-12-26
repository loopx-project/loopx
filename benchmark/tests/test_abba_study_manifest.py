from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import sys

import pytest

from benchmark.runtime.abba_study_manifest import (
    ABBA_STUDY_MANIFEST_SCHEMA_VERSION,
    AbbaStudyManifest,
    CheckpointPin,
    audit_abba_study_manifest,
    checkpoint_pins_from_inventory,
    compose_abba_study_manifest,
    export_abba_statistics_blocks,
    render_abba_study_audit_markdown,
)
from loopx.public_safe_text import TEXT_OWNER_CATEGORIES, classify_private_text


def _h(seed: str) -> str:
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()


def _three_diversified_pins() -> list[CheckpointPin]:
    return [
        CheckpointPin(
            checkpoint_label="vliw_deep_1098",
            task_id="vliw_kernel_optimization",
            stage="deep_high_context",
            checkpoint_sha256=_h("ckpt-vliw-1098"),
            tool_schema_sha256=_h("tool-vliw"),
            frozen_judge_digest=_h("judge-vliw"),
        ),
        CheckpointPin(
            checkpoint_label="frontier_mid_01",
            task_id="frontiercs_algo_opt",
            stage="mid_plateau",
            checkpoint_sha256=_h("ckpt-frontier-01"),
            tool_schema_sha256=_h("tool-frontier"),
            frozen_judge_digest=_h("judge-frontier"),
        ),
        CheckpointPin(
            checkpoint_label="swe_deep_02",
            task_id="swebench_pro_patch",
            stage="deep_multi_dead_end",
            checkpoint_sha256=_h("ckpt-swe-02"),
            tool_schema_sha256=_h("tool-swe"),
            frozen_judge_digest=_h("judge-swe"),
        ),
    ]


def test_compose_12_group_48_slot_manifest_and_full_valid_completion() -> None:
    manifest = compose_abba_study_manifest(
        study_id="abba_4factor_384h_v1",
        checkpoints=_three_diversified_pins(),
        model_id="gpt-5.4",
        reasoning_effort="xhigh",
    )
    assert manifest.schema_version == ABBA_STUDY_MANIFEST_SCHEMA_VERSION
    assert len(manifest.groups) == 12
    assert sum(len(g.slots) for g in manifest.groups) == 48

    initial_audit = audit_abba_study_manifest(manifest)
    assert initial_audit.total_groups == 12
    assert initial_audit.total_slots == 48
    assert initial_audit.completed_slots == 0
    assert initial_audit.target_active_compute_hours == pytest.approx(384.0)
    assert initial_audit.single_task_concentration_warning is False
    assert initial_audit.ready_for_causal_report is False
    assert initial_audit.violations == ()

    # Mark all 48 slots completed with valid >=28,800s active compute, pinned digests, <5% 3D overhead, and ABBA order.
    raw = manifest.to_dict()
    epoch = 1_800_000_000.0
    for group in raw["groups"]:
        for slot in group["slots"]:
            slot["status"] = "completed"
            slot["active_compute_seconds"] = 29_100.0
            slot["excluded_non_active_seconds"] = 2_400.0
            slot["score"] = 1080.0 if slot["arm"] == "treatment" else 1098.0
            slot["observed_tool_schema_sha256"] = group["tool_schema_sha256"]
            slot["observed_frozen_judge_digest"] = group["frozen_judge_digest"]
            slot["control_plane_wall_overhead_ratio"] = 0.018
            slot["control_plane_context_overhead_ratio"] = 0.022
            slot["control_plane_tool_overhead_ratio"] = 0.011
            slot["completed_at_epoch"] = epoch
            epoch += 36_000.0

    completed_manifest = AbbaStudyManifest.from_mapping(raw)
    done_audit = audit_abba_study_manifest(completed_manifest)
    assert done_audit.completed_groups == 12
    assert done_audit.valid_completed_slots == 48
    assert done_audit.violations == ()
    assert done_audit.ready_for_causal_report is True

    md = render_abba_study_audit_markdown(done_audit)
    assert "# ABBA Study Manifest Audit" in md
    assert "Ready for causal report: `True`" in md
    assert classify_private_text(md, categories=TEXT_OWNER_CATEGORIES) is None
    assert classify_private_text(json.dumps(done_audit.to_dict()), categories=TEXT_OWNER_CATEGORIES) is None


def test_audit_flags_under_8h_pin_drift_overhead_and_abba_order_violations() -> None:
    manifest = compose_abba_study_manifest(
        study_id="abba_negative_audit",
        checkpoints=[_three_diversified_pins()[0]],
        model_id="gpt-5.4",
    )
    raw = manifest.to_dict()
    g0 = raw["groups"][0]
    # A1: under 8h floor + tool schema drift
    g0["slots"][0].update(
        {
            "status": "completed",
            "active_compute_seconds": 14_400.0,
            "score": 1100.0,
            "observed_tool_schema_sha256": _h("drifted-tool"),
            "observed_frozen_judge_digest": g0["frozen_judge_digest"],
            "control_plane_wall_overhead_ratio": 0.02,
            "control_plane_context_overhead_ratio": 0.02,
            "control_plane_tool_overhead_ratio": 0.02,
            "completed_at_epoch": 200.0,
        }
    )
    # B1: overhead >= 5% and completed BEFORE A1 (order violation!)
    g0["slots"][1].update(
        {
            "status": "completed",
            "active_compute_seconds": 28_800.0,
            "score": 1085.0,
            "observed_tool_schema_sha256": g0["tool_schema_sha256"],
            "observed_frozen_judge_digest": g0["frozen_judge_digest"],
            "control_plane_wall_overhead_ratio": 0.052,
            "control_plane_context_overhead_ratio": 0.02,
            "control_plane_tool_overhead_ratio": 0.01,
            "completed_at_epoch": 100.0,
        }
    )
    # B2: judge digest drift + missing overhead dim
    g0["slots"][2].update(
        {
            "status": "completed",
            "active_compute_seconds": 28_800.0,
            "score": 1082.0,
            "observed_tool_schema_sha256": g0["tool_schema_sha256"],
            "observed_frozen_judge_digest": _h("drifted-judge"),
            "control_plane_wall_overhead_ratio": 0.01,
            "control_plane_context_overhead_ratio": None,
            "control_plane_tool_overhead_ratio": 0.01,
            "completed_at_epoch": 300.0,
        }
    )
    # A2: valid
    g0["slots"][3].update(
        {
            "status": "completed",
            "active_compute_seconds": 28_800.0,
            "score": 1098.0,
            "observed_tool_schema_sha256": g0["tool_schema_sha256"],
            "observed_frozen_judge_digest": g0["frozen_judge_digest"],
            "control_plane_wall_overhead_ratio": 0.01,
            "control_plane_context_overhead_ratio": 0.01,
            "control_plane_tool_overhead_ratio": 0.01,
            "completed_at_epoch": 400.0,
        }
    )

    audit = audit_abba_study_manifest(AbbaStudyManifest.from_mapping(raw))
    assert audit.completed_groups == 0
    assert audit.valid_completed_slots == 1
    assert audit.ready_for_causal_report is False
    assert audit.single_task_concentration_warning is True
    vset = set(audit.violations)
    assert f"{g0['slots'][0]['slot_id']}:under_active_hour_floor" in vset
    assert f"{g0['slots'][0]['slot_id']}:tool_schema_mismatch" in vset
    assert f"{g0['slots'][1]['slot_id']}:control_plane_overhead_exceeded_5pct" in vset
    assert f"{g0['slots'][2]['slot_id']}:frozen_judge_mismatch" in vset
    assert f"{g0['slots'][2]['slot_id']}:missing_overhead_telemetry" in vset
    assert f"{g0['group_id']}:abba_order_violation" in vset


def test_fail_closed_guards_reject_saturated_ckpt_paid_api_and_control_factor_drift() -> None:
    saturated_pin = CheckpointPin(
        checkpoint_label="grid_2154",
        task_id="grid_saturated",
        stage="mid_plateau",
        checkpoint_sha256=_h("grid"),
        tool_schema_sha256=_h("tool"),
        frozen_judge_digest=_h("judge"),
        paired_eligible=False,
    )
    with pytest.raises(ValueError, match="saturated"):
        compose_abba_study_manifest(
            study_id="bad_saturated",
            checkpoints=[saturated_pin],
            model_id="gpt-5.4",
        )

    with pytest.raises(ValueError, match="Unauthorized subscription_pool"):
        compose_abba_study_manifest(
            study_id="bad_paid_api",
            checkpoints=[_three_diversified_pins()[0]],
            model_id="gpt-5.4",
            subscription_pool="openai_pay_per_token_api",
        )

    manifest = compose_abba_study_manifest(
        study_id="bad_isolation",
        checkpoints=[_three_diversified_pins()[0]],
        model_id="gpt-5.4",
    )
    raw = manifest.to_dict()
    raw["groups"][0]["slots"][1]["factor_settings"]["stride"] = "drifted_control"
    with pytest.raises(ValueError, match="Single-factor isolation violated"):
        AbbaStudyManifest.from_mapping(raw)


def test_cli_compose_and_audit_with_fail_on_violations(tmp_path: Path) -> None:
    pins_path = tmp_path / "pins.json"
    pins_path.write_text(
        json.dumps(
            [
                {
                    "checkpoint_label": pin.checkpoint_label,
                    "task_id": pin.task_id,
                    "stage": pin.stage,
                    "checkpoint_sha256": pin.checkpoint_sha256,
                    "tool_schema_sha256": pin.tool_schema_sha256,
                    "frozen_judge_digest": pin.frozen_judge_digest,
                    "paired_eligible": pin.paired_eligible,
                }
                for pin in _three_diversified_pins()
            ]
        ),
        encoding="utf-8",
    )

    compose_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.abba_study_manifest",
            "compose",
            "--study-id",
            "cli_abba_384h",
            "--checkpoints-json",
            str(pins_path),
            "--model-id",
            "gpt-5.4",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert compose_proc.returncode == 0, compose_proc.stderr
    manifest_dict = json.loads(compose_proc.stdout)
    assert len(manifest_dict["groups"]) == 12
    assert str(tmp_path) not in compose_proc.stdout

    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(json.dumps(manifest_dict), encoding="utf-8")

    audit_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.abba_study_manifest",
            "audit",
            "--manifest-json",
            str(manifest_path),
            "--format",
            "markdown",
            "--fail-on-violations",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert audit_proc.returncode == 0, audit_proc.stderr
    assert "384.00h" in audit_proc.stdout
    assert str(tmp_path) not in audit_proc.stdout

    # Corrupt a completed slot to violate 8h floor and verify exit code 2.
    manifest_dict["groups"][0]["slots"][0]["status"] = "completed"
    manifest_dict["groups"][0]["slots"][0]["active_compute_seconds"] = 600.0
    manifest_path.write_text(json.dumps(manifest_dict), encoding="utf-8")

    fail_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.abba_study_manifest",
            "audit",
            "--manifest-json",
            str(manifest_path),
            "--fail-on-violations",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert fail_proc.returncode == 2
    assert "under_active_hour_floor" in fail_proc.stdout


def test_inventory_bridge_preserves_lower_is_better_polarity_and_exports_stats_blocks(
    tmp_path: Path,
) -> None:
    """Verify PR #12168 inventory -> PR #12180 manifest -> PR #12148 statistics polarity parity."""
    vliw_sha = _h("ckpt-vliw-1098")
    inventory_payload = {
        "schema_version": "benchmark_checkpoint_inventory_v0",
        "bundles": [
            {
                "bundle_label": "real-vliw-ckpts-20261218/ckpt-vliw_deep_1098",
                "ok": True,
                "paired_eligible": True,
                "readiness_status": "ready_for_abba",
                "task_id": "vliw_kernel_optimization",
                "stage": "deep_high_context",
                "checkpoint_sha256": vliw_sha,
                "tool_schema_sha256": _h("tool-vliw"),
                "frozen_judge_digest": _h("judge-vliw"),
                "score_polarity": "lower_is_better",
            },
            # Duplicate digest copy must be deduplicated; pending/saturated bundles excluded.
            {
                "bundle_label": "restored-copy/ckpt-vliw_deep_1098",
                "ok": True,
                "paired_eligible": True,
                "readiness_status": "ready_for_abba",
                "task_id": "vliw_kernel_optimization",
                "stage": "deep_high_context",
                "checkpoint_sha256": vliw_sha,
                "tool_schema_sha256": _h("tool-vliw"),
                "frozen_judge_digest": _h("judge-vliw"),
                "score_polarity": "lower_is_better",
            },
            {
                "bundle_label": "real-grid-ckpts-20261218/ckpt-grid_mid_44e4",
                "ok": False,
                "paired_eligible": False,
                "readiness_status": "verification_failed",
                "task_id": "grid_turing_robot",
                "stage": "mid_plateau",
                "checkpoint_sha256": None,
                "tool_schema_sha256": None,
                "frozen_judge_digest": None,
                "score_polarity": None,
            },
        ],
    }

    pins = checkpoint_pins_from_inventory(inventory_payload)
    assert len(pins) == 1
    assert pins[0].checkpoint_label == "real-vliw-ckpts-20261218-ckpt-vliw_deep_1098"
    assert pins[0].score_polarity == "lower_is_better"

    inv_path = tmp_path / "inventory.json"
    inv_path.write_text(json.dumps(inventory_payload), encoding="utf-8")
    compose_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.abba_study_manifest",
            "compose",
            "--study-id",
            "vliw_from_inventory",
            "--checkpoints-json",
            str(inv_path),
            "--model-id",
            "gpt-5.4",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert compose_proc.returncode == 0, compose_proc.stderr
    raw = json.loads(compose_proc.stdout)
    assert all(g["score_polarity"] == "lower_is_better" for g in raw["groups"])

    # Complete group 0 validly and verify statistics-block export preserves lower_is_better.
    g0 = raw["groups"][0]
    epoch = 1_800_000_000.0
    for slot in g0["slots"]:
        slot["status"] = "completed"
        slot["active_compute_seconds"] = 29_000.0
        slot["excluded_non_active_seconds"] = 1_200.0
        slot["score"] = 1090.0 if slot["arm"] == "treatment" else 1098.0
        slot["observed_tool_schema_sha256"] = g0["tool_schema_sha256"]
        slot["observed_frozen_judge_digest"] = g0["frozen_judge_digest"]
        slot["control_plane_wall_overhead_ratio"] = 0.01
        slot["control_plane_context_overhead_ratio"] = 0.015
        slot["control_plane_tool_overhead_ratio"] = 0.012
        slot["completed_at_epoch"] = epoch
        epoch += 36_000.0

    blocks = export_abba_statistics_blocks(AbbaStudyManifest.from_mapping(raw))
    assert len(blocks) == 1
    assert blocks[0]["score_polarity"] == "lower_is_better"
    assert blocks[0]["case_id"] == "vliw_kernel_optimization"
    assert [s["abba_position"] for s in blocks[0]["slots"]] == ["A1", "B1", "B2", "A2"]
    assert all(s["billing_usd"] == "unknown" for s in blocks[0]["slots"])
    assert all(
        s["wall_overhead_ratio"] == 0.01
        and s["context_overhead_ratio"] == 0.015
        and s["tool_overhead_ratio"] == 0.012
        for s in blocks[0]["slots"]
    )

    # Partial-timestamp ABBA ordering inversion (only 2 of 4 slots stamped) must still fail closed.
    g0["slots"][0]["completed_at_epoch"] = 500.0
    g0["slots"][1]["completed_at_epoch"] = 100.0
    g0["slots"][2]["completed_at_epoch"] = None
    g0["slots"][3]["completed_at_epoch"] = None
    partial_audit = audit_abba_study_manifest(AbbaStudyManifest.from_mapping(raw))
    assert f"{g0['group_id']}:abba_order_violation" in set(partial_audit.violations)
    with pytest.raises(ValueError, match="integrity violations"):
        export_abba_statistics_blocks(AbbaStudyManifest.from_mapping(raw))


def test_completed_slot_missing_timestamp_fails_audit_and_blocks_statistics_export(
    tmp_path: Path,
) -> None:
    manifest = compose_abba_study_manifest(
        study_id="ts_order_guard",
        checkpoints=_three_diversified_pins(),
        model_id="gpt-5.4",
    )
    raw = manifest.to_dict()
    epoch = 1_800_000_000.0
    for grp in raw["groups"]:
        for slot in grp["slots"]:
            slot["status"] = "completed"
            slot["active_compute_seconds"] = 29_000.0
            slot["excluded_non_active_seconds"] = 600.0
            slot["score"] = 100.0 if slot["arm"] == "treatment" else 95.0
            slot["observed_tool_schema_sha256"] = grp["tool_schema_sha256"]
            slot["observed_frozen_judge_digest"] = grp["frozen_judge_digest"]
            slot["control_plane_wall_overhead_ratio"] = 0.01
            slot["control_plane_context_overhead_ratio"] = 0.01
            slot["control_plane_tool_overhead_ratio"] = 0.01
            slot["completed_at_epoch"] = epoch
            epoch += 36_000.0

    # 1. All 48 completed slots stamped in order -> PASS (exit 0), 12 groups exported.
    valid_path = tmp_path / "valid_48.json"
    valid_path.write_text(json.dumps(raw), encoding="utf-8")
    ok_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.abba_study_manifest",
            "audit",
            "--manifest-json",
            str(valid_path),
            "--fail-on-violations",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert ok_proc.returncode == 0, ok_proc.stderr
    assert json.loads(ok_proc.stdout)["ready_for_causal_report"] is True
    assert len(export_abba_statistics_blocks(AbbaStudyManifest.from_mapping(raw))) == 12

    # 2. Removing only group 0's B1 timestamp MUST fail audit (exit 2) and block export.
    missing_ts_raw = json.loads(json.dumps(raw))
    b1_slot = missing_ts_raw["groups"][0]["slots"][1]
    b1_slot["completed_at_epoch"] = None
    missing_path = tmp_path / "missing_b1_ts.json"
    missing_path.write_text(json.dumps(missing_ts_raw), encoding="utf-8")
    fail_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.abba_study_manifest",
            "audit",
            "--manifest-json",
            str(missing_path),
            "--fail-on-violations",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert fail_proc.returncode == 2
    fail_audit = json.loads(fail_proc.stdout)
    assert fail_audit["ready_for_causal_report"] is False
    assert f"{b1_slot['slot_id']}:missing_completed_at_epoch" in fail_audit["violations"]
    with pytest.raises(ValueError, match="missing_completed_at_epoch"):
        export_abba_statistics_blocks(AbbaStudyManifest.from_mapping(missing_ts_raw))


def test_identical_baseline_and_treatment_values_rejected_on_json_restore(
    tmp_path: Path,
) -> None:
    manifest = compose_abba_study_manifest(
        study_id="identical_arm_guard",
        checkpoints=_three_diversified_pins(),
        model_id="gpt-5.4",
    )
    raw = manifest.to_dict()
    epoch = 1_800_000_000.0
    for grp in raw["groups"]:
        for slot in grp["slots"]:
            slot["status"] = "completed"
            slot["active_compute_seconds"] = 29_000.0
            slot["excluded_non_active_seconds"] = 600.0
            slot["score"] = 100.0 if slot["arm"] == "treatment" else 95.0
            slot["observed_tool_schema_sha256"] = grp["tool_schema_sha256"]
            slot["observed_frozen_judge_digest"] = grp["frozen_judge_digest"]
            slot["control_plane_wall_overhead_ratio"] = 0.01
            slot["control_plane_context_overhead_ratio"] = 0.01
            slot["control_plane_tool_overhead_ratio"] = 0.01
            slot["completed_at_epoch"] = epoch
            epoch += 36_000.0

    # Collapse group 0's treatment_value and B1/B2 target factor settings to baseline "off".
    collapsed = json.loads(json.dumps(raw))
    grp0 = collapsed["groups"][0]
    factor_key = grp0["factor"]
    grp0["treatment_value"] = grp0["baseline_value"]
    for slot in grp0["slots"]:
        slot["factor_settings"][factor_key] = grp0["baseline_value"]

    with pytest.raises(ValueError, match="baseline_value and treatment_value must differ"):
        AbbaStudyManifest.from_mapping(collapsed)

    collapsed_path = tmp_path / "collapsed_group0.json"
    collapsed_path.write_text(json.dumps(collapsed), encoding="utf-8")
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.abba_study_manifest",
            "audit",
            "--manifest-json",
            str(collapsed_path),
            "--fail-on-violations",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0

    # Whitespace-only treatment_value MUST also fail closed on JSON restore.
    blank_raw = json.loads(json.dumps(raw))
    blank_grp = blank_raw["groups"][0]
    blank_grp["treatment_value"] = "   "
    for slot in blank_grp["slots"]:
        if slot["arm"] == "treatment":
            slot["factor_settings"][blank_grp["factor"]] = "   "
    with pytest.raises(ValueError, match="treatment_value must be a non-empty string"):
        AbbaStudyManifest.from_mapping(blank_raw)

    # JSON null in treatment_value + B1/B2 factor_settings MUST fail closed (never stringify to "None").
    null_treat_raw = json.loads(json.dumps(raw))
    null_grp = null_treat_raw["groups"][0]
    null_grp["treatment_value"] = None
    for slot in null_grp["slots"]:
        if slot["arm"] == "treatment":
            slot["factor_settings"][null_grp["factor"]] = None
    with pytest.raises(ValueError, match="treatment_value must be a non-empty string"):
        AbbaStudyManifest.from_mapping(null_treat_raw)

    null_path = tmp_path / "null_treatment.json"
    null_path.write_text(json.dumps(null_treat_raw), encoding="utf-8")
    null_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.abba_study_manifest",
            "audit",
            "--manifest-json",
            str(null_path),
            "--fail-on-violations",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert null_proc.returncode != 0

    # JSON null in slot factor_settings alone or baseline_value MUST also fail closed.
    null_slot_raw = json.loads(json.dumps(raw))
    null_slot_raw["groups"][0]["slots"][1]["factor_settings"][null_slot_raw["groups"][0]["factor"]] = None
    with pytest.raises(ValueError, match="factor_settings.*must be a non-empty string"):
        AbbaStudyManifest.from_mapping(null_slot_raw)

    null_base_raw = json.loads(json.dumps(raw))
    null_base_raw["groups"][0]["baseline_value"] = None
    with pytest.raises(ValueError, match="baseline_value must be a non-empty string"):
        AbbaStudyManifest.from_mapping(null_base_raw)


def test_checkpoint_pin_and_group_manifest_reject_non_bool_and_non_numeric_coercion() -> None:
    valid_pin = {
        "checkpoint_label": "vliw-deep-1098",
        "task_id": "vliw_kernel_optimization",
        "stage": "deep_high_context",
        "checkpoint_sha256": "a" * 64,
        "tool_schema_sha256": "b" * 64,
        "frozen_judge_digest": "c" * 64,
    }
    # String "false" MUST NOT coerce via bool("false") == True into an eligible pin.
    for bad_paired in ("false", "true", 0, 1, None, ["false"]):
        bad_pin = dict(valid_pin, paired_eligible=bad_paired)
        with pytest.raises(ValueError, match="paired_eligible must be a boolean"):
            CheckpointPin.from_mapping(bad_pin)

    # Explicit False parses cleanly and is rejected by compose_abba_study_manifest.
    ineligible_pin = CheckpointPin.from_mapping(dict(valid_pin, paired_eligible=False))
    assert ineligible_pin.paired_eligible is False
    with pytest.raises(ValueError, match="Ineligible/saturated checkpoint rejected"):
        compose_abba_study_manifest(
            study_id="reject_ineligible",
            checkpoints=[ineligible_pin],
            model_id="gpt-5.4",
        )

    # Non-numeric, boolean, null, or non-finite min_active_compute_seconds MUST raise ValueError on JSON restore.
    manifest = compose_abba_study_manifest(
        study_id="strict_min_active",
        checkpoints=_three_diversified_pins(),
        model_id="gpt-5.4",
    )
    raw = manifest.to_dict()
    for bad_min in (None, True, False, "28800", float("nan"), float("inf")):
        mutated = json.loads(json.dumps(raw))
        mutated["groups"][0]["min_active_compute_seconds"] = bad_min
        with pytest.raises(ValueError, match="min_active_compute_seconds"):
            AbbaStudyManifest.from_mapping(mutated)
