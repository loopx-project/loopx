from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import sys
from typing import Any

import pytest

from benchmark.runtime.bench_ckpt import pack_bench_ckpt
from benchmark.runtime.checkpoint_inventory import (
    CHECKPOINT_INVENTORY_SCHEMA_VERSION,
    audit_checkpoint_bundle,
    audit_sidecar_qualification,
    build_checkpoint_inventory,
    classify_stage_bucket,
    discover_checkpoint_bundles,
    render_checkpoint_inventory_markdown,
    sanitize_public_error,
)
from loopx.public_safe_text import TEXT_OWNER_CATEGORIES, classify_private_text


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _create_sealed_bundle(
    tmp_path: Path,
    *,
    name: str,
    task_id: str,
    stage: str,
    score: float,
    turn_id: str = "turn-001",
    seq: int = 12,
    extra_point_metadata: dict[str, Any] | None = None,
) -> Path:
    src = tmp_path / f"src-{name}"
    ws = src / "workspace"
    ws.mkdir(parents=True)
    (ws / "solution.py").write_text(f"SCORE = {score}\n", encoding="utf-8")

    ext = src / "external_state"
    ext.mkdir(parents=True)
    (ext / "native_judge_manifest.json").write_text(
        json.dumps({"task_id": task_id, "version": 1}, sort_keys=True),
        encoding="utf-8",
    )
    (ext / "score_task.py").write_text(
        f"import json\nprint(json.dumps({{'score': {score}, 'passed': True}}))\n",
        encoding="utf-8",
    )

    loopx_dir = src / "loopx_state"
    loopx_dir.mkdir(parents=True)
    (loopx_dir / "todos.json").write_text("[]\n", encoding="utf-8")
    (loopx_dir / "quota.json").write_text("{}\n", encoding="utf-8")
    (loopx_dir / "cooldown.json").write_text("{}\n", encoding="utf-8")

    rollout = src / "rollout.jsonl"
    events = [
        {"type": "session_meta", "turn_id": "turn-000", "seq": 1},
        {"type": "turn_end", "turn_id": turn_id, "seq": seq},
    ]
    rollout.write_text("\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8")

    dest = tmp_path / "inventory" / name / "bundle"
    dest.parent.mkdir(parents=True, exist_ok=True)
    pack_bench_ckpt(
        destination=dest,
        task_id=task_id,
        stage=stage,
        workspace=ws,
        external_state=ext,
        rollout_path=rollout,
        turn_id=turn_id,
        seq=seq,
        loopx_state=loopx_dir,
        scorer_argv=[sys.executable, str(ext / "score_task.py")],
        dead_end_fingerprints=[f"dead-{name}"] if stage.startswith("deep") else [],
    )

    if extra_point_metadata:
        manifest_path = dest / "checkpoint.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["point_metadata"].update(extra_point_metadata)
        manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")
    return dest


def test_discover_and_audit_real_packed_bundles_detects_legacy_reseal_and_diversity(tmp_path: Path) -> None:
    mid_bundle = _create_sealed_bundle(
        tmp_path,
        name="sealed-vliw_mid_1108",
        task_id="vliw_kernel_optimization",
        stage="mid_plateau",
        score=1108.0,
    )
    deep_bundle = _create_sealed_bundle(
        tmp_path,
        name="sealed-vliw_deep_1141",
        task_id="vliw_kernel_optimization",
        stage="deep_multi_dead_end",
        score=1141.0,
    )
    sidecar = tmp_path / "inventory" / "grid.json"
    sidecar.write_text(
        json.dumps(
            {
                "CASES_OK": 50.0,
                "CASES_TOTAL": 50.0,
                "TOTAL_SCORE": 2154.0,
                "prior": 2154.0,
                "paired_eligible": False,
            }
        ),
        encoding="utf-8",
    )

    inv_root = tmp_path / "inventory"
    discovered = discover_checkpoint_bundles(inv_root, max_depth=3)
    assert discovered == [deep_bundle.resolve(), mid_bundle.resolve()]

    report = build_checkpoint_inventory(
        discovered,
        root=inv_root,
        sidecar_paths=[sidecar],
    )
    assert report.schema_version == CHECKPOINT_INVENTORY_SCHEMA_VERSION
    assert report.total_bundles == 2
    assert report.verified_bundles == 2
    assert report.failed_bundles == 0
    assert report.ready_for_abba_count == 0
    assert report.reseal_recommended_count == 2
    assert report.ineligible_saturated_count == 0
    assert report.unique_task_ids == ("vliw_kernel_optimization",)
    assert report.stage_counts == {"early": 0, "mid": 1, "deep": 1, "other": 0, "unknown": 0}
    assert report.single_task_concentration_warning is True
    assert set(report.diversity_warnings) == {
        "single_task_concentration",
        "missing_early_stage",
        "legacy_bundles_missing_tool_schema",
        "legacy_bundles_missing_frozen_judge",
        "saturated_baselines_excluded",
    }

    for bundle in report.bundles:
        assert bundle.ok is True
        assert bundle.integrity_verified is True
        assert bundle.entity_archive_verified is True
        assert bundle.external_judge_asset_count == 2
        assert bundle.external_judge_assets_sha256 is not None
        assert bundle.readiness_status == "reseal_recommended"
        assert set(bundle.upgrade_actions) == {
            "reseal_with_tool_schema",
            "pin_frozen_judge_digest",
            "record_active_compute_seconds",
        }

    assert len(report.sidecar_qualifications) == 1
    grid = report.sidecar_qualifications[0]
    assert grid.label == "grid"
    assert grid.paired_eligible is False
    assert grid.saturated is True
    assert grid.ineligible_reason == "saturated_baseline_matches_prior_ceiling"

    rendered_json = json.dumps(report.to_dict(), sort_keys=True)
    rendered_md = render_checkpoint_inventory_markdown(report)
    assert str(tmp_path) not in rendered_json
    assert str(tmp_path) not in rendered_md
    assert classify_private_text(rendered_json, categories=TEXT_OWNER_CATEGORIES) is None
    assert classify_private_text(rendered_md, categories=TEXT_OWNER_CATEGORIES) is None


def test_hardened_and_saturated_bundles_classified_without_single_task_warning(tmp_path: Path) -> None:
    tool_sha = _sha256("tool-schema-v1")
    judge_sha = _sha256("frozen-judge-v1")
    ckpt_a = _sha256("ckpt-a")
    ckpt_b = _sha256("ckpt-b")
    ckpt_c = _sha256("ckpt-c")

    bundles = [
        tmp_path / "a" / "bundle",
        tmp_path / "b" / "bundle",
        tmp_path / "c" / "bundle",
    ]
    for path in bundles:
        path.mkdir(parents=True)

    fake_results = {
        bundles[0].resolve(): {
            "ok": True,
            "integrity_verified": True,
            "entity_archive_verified": True,
            "checkpoint_sha256": ckpt_a,
            "task_id": "vliw_kernel_optimization",
            "stage": "early_exploration",
            "score": 1450.0,
            "turn_id": "t1",
            "seq": 10,
            "visible_history_sha256": _sha256("hist-a"),
            "workspace_file_count": 4,
            "settled_effect_ids": ["e1"],
            "dead_end_fingerprints": [],
            "tool_schema_sha256": tool_sha,
            "frozen_judge_digest": judge_sha,
            "active_compute_seconds": 3600.0,
            "paired_eligible": True,
            "manifest": {"point_metadata": {}, "artifact_witness": {"external_state": []}},
        },
        bundles[1].resolve(): {
            "ok": True,
            "integrity_verified": True,
            "entity_archive_verified": True,
            "checkpoint_sha256": ckpt_b,
            "task_id": "frontiercs_algo_opt",
            "stage": "mid_plateau",
            "score": 78.5,
            "turn_id": "t2",
            "seq": 22,
            "visible_history_sha256": _sha256("hist-b"),
            "workspace_file_count": 6,
            "settled_effect_ids": ["e1", "e2"],
            "dead_end_fingerprints": [],
            "tool_schema_sha256": tool_sha,
            "frozen_judge_digest": judge_sha,
            "active_compute_seconds": 7200.0,
            "paired_eligible": True,
            "manifest": {"point_metadata": {}, "artifact_witness": {"external_state": []}},
        },
        bundles[2].resolve(): {
            "ok": True,
            "integrity_verified": True,
            "entity_archive_verified": True,
            "checkpoint_sha256": ckpt_c,
            "task_id": "grid_saturated_task",
            "stage": "deep_high_context",
            "score": 2154.0,
            "turn_id": "t3",
            "seq": 40,
            "visible_history_sha256": _sha256("hist-c"),
            "workspace_file_count": 3,
            "settled_effect_ids": [],
            "dead_end_fingerprints": [],
            "tool_schema_sha256": tool_sha,
            "frozen_judge_digest": judge_sha,
            "active_compute_seconds": 14400.0,
            "paired_eligible": False,
            "paired_ineligible_reason": "baseline_score_saturated",
            "manifest": {"point_metadata": {}, "artifact_witness": {"external_state": []}},
        },
    }

    report = build_checkpoint_inventory(
        bundles,
        root=tmp_path,
        verify_fn=lambda path: fake_results[path.resolve()],
    )
    assert report.ready_for_abba_count == 2
    assert report.reseal_recommended_count == 0
    assert report.ineligible_saturated_count == 1
    assert report.unique_task_ids == ("frontiercs_algo_opt", "vliw_kernel_optimization")
    assert report.single_task_concentration_warning is False
    assert report.diversity_warnings == ("missing_deep_stage", "saturated_baselines_excluded")
    assert report.bundles[0].upgrade_actions == ()
    assert report.bundles[2].readiness_status == "ineligible_saturated"
    assert report.bundles[2].upgrade_actions == ("exclude_saturated_baseline",)


def test_corrupted_bundle_fails_closed_and_redacts_local_paths(tmp_path: Path) -> None:
    corrupt = tmp_path / "broken_ckpt" / "bundle"
    corrupt.mkdir(parents=True)
    (corrupt / "checkpoint.json").write_text('{"sha256": "not-a-valid-sha"}\n', encoding="utf-8")

    record = audit_checkpoint_bundle(corrupt, root=tmp_path)
    assert record.ok is False
    assert record.readiness_status == "verification_failed"
    assert record.upgrade_actions == ("repair_corrupted_bundle",)
    assert record.error is not None
    assert str(tmp_path) not in record.error

    sanitized = sanitize_public_error(
        "Failed reading /Users/alice/private/ckpt/bundle and file:///tmp/secret.json"
    )
    assert "/Users/alice" not in sanitized
    assert "file:///tmp" not in sanitized
    assert "<local_path>" in sanitized


def test_sidecar_qualification_rejects_non_object_and_flags_non_saturated(tmp_path: Path) -> None:
    non_object = tmp_path / "list.json"
    non_object.write_text("[1, 2, 3]\n", encoding="utf-8")
    with pytest.raises(ValueError, match="object"):
        audit_sidecar_qualification(non_object)

    eligible_json = tmp_path / "headroom.json"
    eligible_json.write_text(
        json.dumps({"CASES_OK": 38, "CASES_TOTAL": 50, "TOTAL_SCORE": 1520.0, "prior": 2154.0}),
        encoding="utf-8",
    )
    rec = audit_sidecar_qualification(eligible_json, root=tmp_path)
    assert rec.paired_eligible is True
    assert rec.saturated is False
    assert rec.ineligible_reason is None
    assert classify_stage_bucket("early_exploration") == "early"
    assert classify_stage_bucket("mid_plateau") == "mid"
    assert classify_stage_bucket("deep_high_context") == "deep"
    assert classify_stage_bucket("custom_stage") == "other"
    assert classify_stage_bucket(None) == "unknown"


def test_cli_json_markdown_and_fail_exit_codes(tmp_path: Path) -> None:
    _create_sealed_bundle(
        tmp_path,
        name="sealed-cli-mid",
        task_id="vliw_kernel_optimization",
        stage="mid_plateau",
        score=1108.0,
    )
    inv_root = tmp_path / "inventory"

    json_proc = subprocess.run(
        [sys.executable, "-m", "benchmark.runtime.checkpoint_inventory", "--root", str(inv_root)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert json_proc.returncode == 0, json_proc.stderr
    payload = json.loads(json_proc.stdout)
    assert payload["schema_version"] == CHECKPOINT_INVENTORY_SCHEMA_VERSION
    assert payload["summary"]["verified_bundles"] == 1
    assert str(tmp_path) not in json_proc.stdout

    reseal_gate_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.checkpoint_inventory",
            "--root",
            str(inv_root),
            "--fail-on-reseal-needed",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert reseal_gate_proc.returncode == 3

    md_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.checkpoint_inventory",
            "--root",
            str(inv_root),
            "--format",
            "markdown",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert md_proc.returncode == 0, md_proc.stderr
    assert "# Benchmark Checkpoint Readiness Inventory" in md_proc.stdout
    assert "reseal_recommended" in md_proc.stdout
    assert str(tmp_path) not in md_proc.stdout

    broken = tmp_path / "broken-cli" / "bundle"
    broken.mkdir(parents=True)
    (broken / "checkpoint.json").write_text('{"sha256":"bad"}\n', encoding="utf-8")
    fail_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.checkpoint_inventory",
            "--bundle",
            str(broken),
            "--fail-on-unverified",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert fail_proc.returncode == 2
    assert str(tmp_path) not in fail_proc.stdout


def test_point_metadata_fallback_extracts_hardening_fields_without_top_level_keys(tmp_path: Path) -> None:
    bundle = tmp_path / "fallback" / "bundle"
    bundle.mkdir(parents=True)
    tool_sha = _sha256("tool-meta")
    judge_sha = _sha256("judge-meta")
    record = audit_checkpoint_bundle(
        bundle,
        root=tmp_path,
        verify_fn=lambda _p: {
            "ok": True,
            "integrity_verified": True,
            "entity_archive_verified": True,
            "checkpoint_sha256": _sha256("ckpt-meta"),
            "task_id": "vliw_kernel_optimization",
            "stage": "deep_high_context",
            "score": 1098.0,
            "turn_id": "t54",
            "seq": 54,
            "visible_history_sha256": _sha256("hist-meta"),
            "workspace_file_count": 12,
            "settled_effect_ids": ["e1"],
            "dead_end_fingerprints": [],
            "manifest": {
                "point_metadata": {
                    "tool_schema_sha256": tool_sha,
                    "frozen_judge_digest": judge_sha,
                    "active_compute_seconds": 28800.0,
                    "paired_eligible": True,
                },
                "artifact_witness": {
                    "external_state": [
                        {"path": "score_vliw.py", "kind": "file", "sha256": _sha256("scorer")},
                    ]
                },
            },
        },
    )
    assert record.readiness_status == "ready_for_abba"
    assert record.tool_schema_sha256 == tool_sha
    assert record.frozen_judge_digest == judge_sha
    assert record.active_compute_seconds == 28800.0
    assert record.external_judge_asset_count == 1
    assert record.external_judge_assets_sha256 is not None
    assert record.upgrade_actions == ()


def test_discovery_skips_joint_wrappers_and_deduplicates_stage_counts_by_sha256(tmp_path: Path) -> None:
    bundle = _create_sealed_bundle(
        tmp_path,
        name="sealed-vliw_mid_1108",
        task_id="vliw_kernel_optimization",
        stage="mid_plateau",
        score=1108.0,
    )
    # Create a joint-pin wrapper directory mimicking real sealed-vliw_*/joint layouts.
    joint_dir = tmp_path / "inventory" / "sealed-vliw_mid_1108" / "joint"
    (joint_dir / "components").mkdir(parents=True)
    (joint_dir / "checkpoint.json").write_text(
        json.dumps(
            {
                "schema_version": "loopx_checkpoint_artifact_set_v0",
                "components": [{"id": "bench_ckpt"}, {"id": "codex_history"}],
                "point_metadata": {"task_id": "vliw_kernel_optimization", "score": 1108},
            }
        ),
        encoding="utf-8",
    )

    inv_root = tmp_path / "inventory"
    discovered = discover_checkpoint_bundles(inv_root, max_depth=3)
    assert discovered == [bundle.resolve()]

    # Passing the same checkpoint_sha256 twice (e.g., original + restored materialized copy)
    # must report 1 unique verified checkpoint and 1 duplicate copy without inflating stage counts.
    dup_sha = _sha256("dup-ckpt")
    fake_bundle_a = tmp_path / "copy-a" / "bundle"
    fake_bundle_b = tmp_path / "copy-b" / "bundle"
    fake_bundle_a.mkdir(parents=True)
    fake_bundle_b.mkdir(parents=True)
    report = build_checkpoint_inventory(
        [fake_bundle_a, fake_bundle_b],
        root=tmp_path,
        verify_fn=lambda _p: {
            "ok": True,
            "integrity_verified": True,
            "entity_archive_verified": True,
            "checkpoint_sha256": dup_sha,
            "task_id": "vliw_kernel_optimization",
            "stage": "mid_plateau",
            "score": 1108.0,
            "turn_id": "t25",
            "seq": 25,
            "visible_history_sha256": _sha256("hist-dup"),
            "workspace_file_count": 12,
            "settled_effect_ids": [],
            "dead_end_fingerprints": [],
            "manifest": {"point_metadata": {}, "artifact_witness": {"external_state": []}},
        },
    )
    assert report.verified_bundles == 2
    assert report.unique_verified_checkpoint_count == 1
    assert report.duplicate_bundle_count == 1
    assert report.stage_counts == {"early": 0, "mid": 1, "deep": 0, "other": 0, "unknown": 0}


def test_nested_bench_ckpt_v0_point_metadata_and_pending_turn_classification(tmp_path: Path) -> None:
    """Verify compatibility with nested PR #12155 point_metadata and mid-turn capture failures."""
    tool_sha = _sha256("nested-tool-schema")
    judge_sha = _sha256("nested-frozen-judge")

    hardened = tmp_path / "nested-hardened" / "bundle"
    hardened.mkdir(parents=True)
    hardened_rec = audit_checkpoint_bundle(
        hardened,
        root=tmp_path,
        verify_fn=lambda _p: {
            "ok": True,
            "integrity_verified": True,
            "entity_archive_verified": True,
            "checkpoint_sha256": _sha256("nested-ckpt-hardened"),
            "task_id": "vliw_kernel_optimization",
            "stage": "deep_high_context",
            "score": 1098.0,
            "turn_id": "t54",
            "seq": 54,
            "visible_history_sha256": _sha256("nested-hist"),
            "workspace_file_count": 12,
            "settled_effect_ids": ["e1"],
            "dead_end_fingerprints": [],
            "manifest": {
                "point_metadata": {
                    "native_session": {"tool_schema_sha256": tool_sha},
                    "score_receipt": {"frozen_judge_digest": judge_sha},
                    "paired_eligibility": {
                        "paired_eligible": True,
                        "paired_ineligible_reason": None,
                        "score_polarity": "lower_is_better",
                        "max_possible_score": 500.0,
                    },
                    "active_compute_seconds": 28800.0,
                },
                "artifact_witness": {"external_state": []},
            },
        },
    )
    assert hardened_rec.readiness_status == "ready_for_abba"
    assert hardened_rec.tool_schema_sha256 == tool_sha
    assert hardened_rec.frozen_judge_digest == judge_sha
    assert hardened_rec.paired_eligible is True
    assert hardened_rec.score_polarity == "lower_is_better"
    assert hardened_rec.upgrade_actions == ()
    assert hardened_rec.to_dict()["score_polarity"] == "lower_is_better"

    saturated = tmp_path / "nested-saturated" / "bundle"
    saturated.mkdir(parents=True)
    saturated_rec = audit_checkpoint_bundle(
        saturated,
        root=tmp_path,
        verify_fn=lambda _p: {
            "ok": True,
            "integrity_verified": True,
            "entity_archive_verified": True,
            "checkpoint_sha256": _sha256("nested-ckpt-saturated"),
            "task_id": "grid_turing_robot",
            "stage": "mid_plateau",
            "score": 2154.0,
            "turn_id": "t20",
            "seq": 20,
            "visible_history_sha256": _sha256("nested-hist-sat"),
            "workspace_file_count": 6,
            "settled_effect_ids": [],
            "dead_end_fingerprints": [],
            "manifest": {
                "point_metadata": {
                    "native_session": {"tool_schema_sha256": tool_sha},
                    "score_receipt": {"frozen_judge_digest": judge_sha},
                    "paired_eligibility": {
                        "paired_eligible": False,
                        "paired_ineligible_reason": "score_already_saturated",
                        "score_polarity": "higher_is_better",
                        "max_possible_score": 2154.0,
                    },
                },
                "artifact_witness": {"external_state": []},
            },
        },
    )
    assert saturated_rec.paired_eligible is False
    assert saturated_rec.paired_ineligible_reason == "score_already_saturated"
    assert saturated_rec.readiness_status == "ineligible_saturated"
    assert saturated_rec.score_polarity == "higher_is_better"
    assert saturated_rec.upgrade_actions == ("exclude_saturated_baseline",)

    pending_turn = tmp_path / "pending-turn" / "bundle"
    pending_turn.mkdir(parents=True)

    def _raise_pending(_p: Path) -> dict[str, Any]:
        raise ValueError("Checkpoint contains a pending benchmark turn")

    pending_rec = audit_checkpoint_bundle(pending_turn, root=tmp_path, verify_fn=_raise_pending)
    assert pending_rec.ok is False
    assert pending_rec.readiness_status == "verification_failed"
    assert pending_rec.paired_eligible is False
    assert pending_rec.paired_ineligible_reason == "pending_benchmark_turn"
    assert pending_rec.upgrade_actions == ("recapture_at_settled_turn",)
    assert pending_rec.score_polarity is None


def test_root_discovery_flags_sealed_bench_ckpt_missing_components_dir(tmp_path: Path) -> None:
    import shutil

    # 1. Valid sealed bundle + valid joint wrapper under same root.
    good_bundle = _create_sealed_bundle(
        tmp_path / "good-root",
        name="good-vliw",
        task_id="vliw_kernel_optimization",
        stage="mid_plateau",
        score=1108.0,
    )
    joint_dir = tmp_path / "good-root" / "inventory" / "joint-wrapper"
    (joint_dir / "components").mkdir(parents=True)
    (joint_dir / "checkpoint.json").write_text(
        json.dumps(
            {
                "schema_version": "loopx_checkpoint_artifact_set_v0",
                "components": [{"id": "bench_ckpt"}, {"id": "codex_history"}],
                "point_metadata": {"task_id": "vliw_kernel_optimization", "score": 1108},
            }
        ),
        encoding="utf-8",
    )
    good_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.checkpoint_inventory",
            "--root",
            str(tmp_path / "good-root" / "inventory"),
            "--fail-on-unverified",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert good_proc.returncode == 0, good_proc.stderr
    assert json.loads(good_proc.stdout)["summary"]["verified_bundles"] == 1

    # 2. Sealed bench_ckpt whose entire components/ directory was lost during interrupted copy.
    broken_bundle = _create_sealed_bundle(
        tmp_path / "broken-root",
        name="broken-vliw",
        task_id="vliw_kernel_optimization",
        stage="deep_high_context",
        score=1098.0,
    )
    shutil.rmtree(broken_bundle / "components")
    assert not (broken_bundle / "components").exists()
    assert (broken_bundle / "checkpoint.json").is_file()

    # Both --root and --bundle MUST report 1 failed bundle and exit 2.
    root_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.checkpoint_inventory",
            "--root",
            str(tmp_path / "broken-root" / "inventory"),
            "--fail-on-unverified",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert root_proc.returncode == 2
    root_report = json.loads(root_proc.stdout)
    assert root_report["summary"]["total_bundles"] == 1
    assert root_report["summary"]["failed_bundles"] == 1

    bundle_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.checkpoint_inventory",
            "--bundle",
            str(broken_bundle),
            "--fail-on-unverified",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert bundle_proc.returncode == 2
    bundle_report = json.loads(bundle_proc.stdout)
    assert bundle_report["summary"]["failed_bundles"] == 1
    assert good_bundle.exists()


def test_missing_active_compute_seconds_requires_reseal_while_recorded_zero_is_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import benchmark.runtime.checkpoint_inventory as ci_mod

    tool_sha = _sha256("active-gate-tool")
    judge_sha = _sha256("active-gate-judge")

    missing_dir = tmp_path / "missing-active" / "bundle"
    missing_dir.mkdir(parents=True)
    zero_dir = tmp_path / "zero-active" / "bundle"
    zero_dir.mkdir(parents=True)

    def _make_verified(active_val: float | None, ckpt_tag: str) -> dict[str, Any]:
        pm: dict[str, Any] = {
            "native_session": {"tool_schema_sha256": tool_sha},
            "score_receipt": {"frozen_judge_digest": judge_sha},
            "paired_eligibility": {"paired_eligible": True, "score_polarity": "lower_is_better"},
        }
        if active_val is not None:
            pm["active_compute_seconds"] = active_val
        return {
            "ok": True,
            "integrity_verified": True,
            "entity_archive_verified": True,
            "checkpoint_sha256": _sha256(ckpt_tag),
            "task_id": "vliw_kernel_optimization",
            "stage": "mid_progress",
            "score": 1098.0,
            "turn_id": "t10",
            "seq": 10,
            "visible_history_sha256": _sha256(f"hist-{ckpt_tag}"),
            "workspace_file_count": 4,
            "settled_effect_ids": ["e1"],
            "dead_end_fingerprints": [],
            "manifest": {"point_metadata": pm, "artifact_witness": {"external_state": []}},
        }

    # 1. Missing active_compute_seconds (None) MUST stay reseal_recommended & fail strict CLI (exit 3).
    rec_missing = audit_checkpoint_bundle(
        missing_dir,
        root=tmp_path,
        verify_fn=lambda _p: _make_verified(None, "ckpt-missing-active"),
    )
    assert rec_missing.ok is True
    assert rec_missing.paired_eligible is True
    assert rec_missing.active_compute_seconds is None
    assert rec_missing.upgrade_actions == ("record_active_compute_seconds",)
    assert rec_missing.readiness_status == "reseal_recommended"

    orig_build = ci_mod.build_checkpoint_inventory
    monkeypatch.setattr(
        ci_mod,
        "build_checkpoint_inventory",
        lambda *a, **kw: orig_build(*a, verify_fn=lambda _p: _make_verified(None, "ckpt-missing-active"), **kw),
    )
    assert ci_mod.main(["--bundle", str(missing_dir), "--fail-on-reseal-needed"]) == 3

    # 2. Explicitly recorded 0.0 active_compute_seconds IS distinguished from None & stays ready_for_abba (exit 0).
    rec_zero = audit_checkpoint_bundle(
        zero_dir,
        root=tmp_path,
        verify_fn=lambda _p: _make_verified(0.0, "ckpt-zero-active"),
    )
    assert rec_zero.ok is True
    assert rec_zero.paired_eligible is True
    assert rec_zero.active_compute_seconds == 0.0
    assert rec_zero.upgrade_actions == ()
    assert rec_zero.readiness_status == "ready_for_abba"

    monkeypatch.setattr(
        ci_mod,
        "build_checkpoint_inventory",
        lambda *a, **kw: orig_build(*a, verify_fn=lambda _p: _make_verified(0.0, "ckpt-zero-active"), **kw),
    )
    assert ci_mod.main(["--bundle", str(zero_dir), "--fail-on-reseal-needed"]) == 0

    # 3. Negative or non-finite active_compute_seconds MUST fail closed (reseal_recommended + exit 3).
    for label_suffix, bad_val in (("neg", -1.0), ("nan", float("nan")), ("inf", float("inf"))):
        bad_dir = tmp_path / f"bad-active-{label_suffix}" / "bundle"
        bad_dir.mkdir(parents=True)
        rec_bad = audit_checkpoint_bundle(
            bad_dir,
            root=tmp_path,
            verify_fn=lambda _p, bv=bad_val, tag=label_suffix: _make_verified(bv, f"ckpt-bad-{tag}"),
        )
        assert rec_bad.ok is True
        assert rec_bad.paired_eligible is True
        assert rec_bad.active_compute_seconds is None
        assert rec_bad.upgrade_actions == ("record_active_compute_seconds",)
        assert rec_bad.readiness_status == "reseal_recommended"

        monkeypatch.setattr(
            ci_mod,
            "build_checkpoint_inventory",
            lambda *a, bv=bad_val, tag=label_suffix, **kw: orig_build(
                *a, verify_fn=lambda _p: _make_verified(bv, f"ckpt-bad-{tag}"), **kw
            ),
        )
        assert ci_mod.main(["--bundle", str(bad_dir), "--fail-on-reseal-needed"]) == 3


def test_sidecar_qualification_rejects_non_boolean_paired_eligible_string(tmp_path: Path) -> None:
    # 1. JSON boolean false preserves paired_eligible=False and explicit reason="excluded".
    valid_false = tmp_path / "valid_false.json"
    valid_false.write_text(
        json.dumps(
            {
                "CASES_OK": 38,
                "CASES_TOTAL": 50,
                "TOTAL_SCORE": 1520,
                "prior": 2154,
                "paired_eligible": False,
                "paired_ineligible_reason": "excluded",
            }
        ),
        encoding="utf-8",
    )
    ok_rec = audit_sidecar_qualification(valid_false, root=tmp_path)
    assert ok_rec.paired_eligible is False
    assert ok_rec.ineligible_reason == "excluded"

    # 2. String "false" MUST NOT be coerced to True by bool("false"); API & CLI fail closed.
    str_false = tmp_path / "str_false.json"
    str_false.write_text(
        json.dumps(
            {
                "CASES_OK": 38,
                "CASES_TOTAL": 50,
                "TOTAL_SCORE": 1520,
                "prior": 2154,
                "paired_eligible": "false",
                "paired_ineligible_reason": "excluded",
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="paired_eligible must be a JSON boolean"):
        audit_sidecar_qualification(str_false, root=tmp_path)

    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.checkpoint_inventory",
            "--qualification-json",
            str(str_false),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode != 0
    assert "paired_eligible must be a JSON boolean" in proc.stderr

    # 3. Non-boolean paired_eligible in bundle manifest also fails closed as ineligible.
    bad_bundle = tmp_path / "bad-bool-bundle" / "bundle"
    bad_bundle.mkdir(parents=True)
    rec = audit_checkpoint_bundle(
        bad_bundle,
        root=tmp_path,
        verify_fn=lambda _p: {
            "ok": True,
            "integrity_verified": True,
            "entity_archive_verified": True,
            "checkpoint_sha256": _sha256("bad-bool-ckpt"),
            "task_id": "vliw_kernel_optimization",
            "stage": "mid_plateau",
            "score": 1108.0,
            "turn_id": "t25",
            "seq": 25,
            "visible_history_sha256": _sha256("bad-bool-hist"),
            "workspace_file_count": 4,
            "settled_effect_ids": ["e1"],
            "dead_end_fingerprints": [],
            "manifest": {
                "point_metadata": {
                    "native_session": {"tool_schema_sha256": _sha256("t")},
                    "score_receipt": {"frozen_judge_digest": _sha256("j")},
                    "active_compute_seconds": 100.0,
                    "paired_eligibility": {
                        "paired_eligible": "false",
                        "paired_ineligible_reason": "excluded",
                    },
                },
                "artifact_witness": {"external_state": []},
            },
        },
    )
    assert rec.paired_eligible is False
    assert rec.paired_ineligible_reason == "excluded"
    assert rec.readiness_status == "ineligible_saturated"


def test_audit_bundle_requires_strict_bools_sha256_and_finite_score_and_sidecar_bounds(
    tmp_path: Path,
) -> None:
    def _base_verified() -> dict[str, Any]:
        return {
            "ok": True,
            "integrity_verified": True,
            "entity_archive_verified": True,
            "checkpoint_sha256": _sha256("strict-ckpt"),
            "task_id": "vliw_kernel_optimization",
            "stage": "mid_plateau",
            "score": 1108.0,
            "turn_id": "t25",
            "seq": 25,
            "visible_history_sha256": _sha256("strict-hist"),
            "workspace_file_count": 4,
            "settled_effect_ids": ["e1"],
            "dead_end_fingerprints": [],
            "manifest": {
                "point_metadata": {
                    "native_session": {"tool_schema_sha256": _sha256("t")},
                    "score_receipt": {"frozen_judge_digest": _sha256("j")},
                    "active_compute_seconds": 100.0,
                },
                "artifact_witness": {"external_state": []},
            },
        }

    for tag, patch in (
        ("str-ok", {"ok": "false"}),
        ("str-integrity", {"integrity_verified": "false"}),
        ("missing-sha", {"checkpoint_sha256": None}),
        ("nan-score", {"score": float("nan")}),
    ):
        bdir = tmp_path / f"bad-{tag}" / "bundle"
        bdir.mkdir(parents=True)
        payload = {**_base_verified(), **patch}
        rec = audit_checkpoint_bundle(bdir, root=tmp_path, verify_fn=lambda _p, d=payload: d)
        assert rec.ok is False, tag
        assert rec.paired_eligible is False, tag
        assert rec.readiness_status == "verification_failed", tag

    # Sidecar with CASES_OK > CASES_TOTAL or negative counts MUST fail closed.
    for tag, bad_sidecar in (
        ("ok-gt-total", {"CASES_OK": 12, "CASES_TOTAL": 10, "TOTAL_SCORE": 100, "prior": 100}),
        ("neg-ok", {"CASES_OK": -1, "CASES_TOTAL": 10, "TOTAL_SCORE": 100, "prior": 100}),
    ):
        p = tmp_path / f"sidecar-{tag}.json"
        p.write_text(json.dumps(bad_sidecar), encoding="utf-8")
        with pytest.raises(ValueError, match="CASES_OK"):
            audit_sidecar_qualification(p, root=tmp_path)
