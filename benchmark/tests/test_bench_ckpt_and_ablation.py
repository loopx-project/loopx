"""Unit, negative-case, and deterministic smoke tests for bench_ckpt and ckpt_ablation."""
from __future__ import annotations

import functools
import json
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from benchmark.runtime.bench_ckpt import (
    BENCH_CKPT_QUALIFICATION_SCHEMA,
    BENCH_CKPT_SCHEMA,
    assert_not_historical_effect_replay,
    clone_exclusive_lock,
    extract_visible_history_prefix,
    pack_bench_ckpt,
    restore_bench_ckpt,
    verify_bench_ckpt,
)
from benchmark.runtime.bench_ckpt_configs import (
    FORMAL_ABBA_BLOCK_MIN_ACTIVE_SECONDS,
    FORMAL_ABBA_SLOT_MIN_ACTIVE_SECONDS,
    build_long_horizon_study_manifest,
    build_one_click_capture_request,
    load_study_manifest,
)
from benchmark.runtime.ckpt_ablation import (
    CANONICAL_ABLATION_ARMS,
    CKPT_ABLATION_SUMMARY_SCHEMA,
    ArmSwitchContract,
    FaultStopPolicy,
    build_abba_schedule,
    compute_active_compute_accounting,
    deterministic_smoke_arm_driver,
    enforce_local_subscription_only,
    evaluate_auto_fold_high_watermark,
    resolve_metric_direction,
    run_ckpt_ablation,
    select_highest_headroom_subscription,
    summarize_ablation_results,
)
from benchmark.tests.qualify_checkpoint_joint import qualify_local_bundle


def _build_fixture_run(root: Path) -> dict[str, object]:
    """Create a realistic mid-run optimization fixture with dead ends + build artifacts."""
    root = root.resolve()
    workspace = root / "workspace"
    (workspace / "build").mkdir(parents=True)
    (workspace / "solver.py").write_text(
        "def solve(x: int) -> int:\n    return x * 2 + 10\n", encoding="utf-8"
    )
    # Untracked build artifact must also be preserved byte-for-byte.
    (workspace / "build" / "kernel.bin").write_bytes(b"\x7fBIN\x00\x01\x02\x03")
    (workspace / "candidate_state.json").write_text(
        json.dumps({"bonus": 40.0, "attempts": ["dead-end-v1", "dead-end-v2"]}, indent=2) + "\n",
        encoding="utf-8",
    )

    external_state = root / "external_state"
    external_state.mkdir(parents=True)
    scorer = external_state / "score.py"
    scorer.write_text(
        "import json, os\n"
        "from pathlib import Path\n"
        "ws = Path(os.environ['BENCH_CKPT_WORKSPACE'])\n"
        "ext = Path(os.environ['BENCH_CKPT_EXTERNAL_STATE'])\n"
        "state = json.loads((ws / 'candidate_state.json').read_text())\n"
        "bias = json.loads((ext / 'fixture.json').read_text())['base']\n"
        "artifact_ok = (ws / 'build' / 'kernel.bin').read_bytes().startswith(b'\\x7fBIN')\n"
        "score = round(float(bias) + float(state['bonus']) + (10.0 if artifact_ok else 0.0), 4)\n"
        "print(json.dumps({'score': score, 'passed': True, 'metrics': {'artifact_ok': artifact_ok}}))\n",
        encoding="utf-8",
    )
    (external_state / "fixture.json").write_text(json.dumps({"base": 0.0}) + "\n", encoding="utf-8")

    rollout = root / "rollout-session.jsonl"
    events = [
        {"seq": 0, "turn_id": "turn-001", "role": "user", "text": "Start optimization."},
        {"seq": 1, "turn_id": "turn-001", "role": "assistant", "attempt": "dead-end-v1", "score": 32.0},
        {"seq": 2, "turn_id": "turn-002", "role": "assistant", "attempt": "dead-end-v2", "score": 41.0},
        {"seq": 3, "turn_id": "turn-003", "role": "assistant", "attempt": "plateau-v3", "score": 50.0},
        {"seq": 4, "turn_id": "turn-004", "role": "assistant", "attempt": "post-boundary-not-in-prefix", "score": 51.0},
    ]
    rollout.write_text(
        "".join(json.dumps(e) + "\n" for e in events), encoding="utf-8"
    )

    loopx_state = root / "loopx_state"
    loopx_state.mkdir(parents=True)
    (loopx_state / "todos.json").write_text(
        json.dumps([{"todo_id": "todo_plateau_001", "status": "open"}], indent=2) + "\n",
        encoding="utf-8",
    )
    (loopx_state / "quota.json").write_text(
        json.dumps({"settled_effect_ids": ["eff-001", "eff-002", "eff-003"]}, indent=2) + "\n",
        encoding="utf-8",
    )
    (loopx_state / "cooldown.json").write_text(
        json.dumps({"submission_cooldown_seconds": 3600, "last_submission_turn": "turn-003"}, indent=2) + "\n",
        encoding="utf-8",
    )

    return {
        "workspace": workspace,
        "external_state": external_state,
        "rollout": rollout,
        "loopx_state": loopx_state,
        "scorer_argv": [sys.executable, str(scorer)],
        "dead_ends": ["dead-end-v1", "dead-end-v2"],
    }


def test_pack_verify_double_clean_restore_and_dual_mode_isolation(tmp_path: Path) -> None:
    fx = _build_fixture_run(tmp_path / "src")
    ckpt_dir = (tmp_path / "ckpt-mid-plateau").resolve()

    packed = pack_bench_ckpt(
        destination=ckpt_dir,
        task_id="grid_turing_robot",
        stage="mid_plateau",
        workspace=fx["workspace"],
        external_state=fx["external_state"],
        rollout_path=fx["rollout"],
        turn_id="turn-003",
        seq=3,
        loopx_state=fx["loopx_state"],
        scorer_argv=fx["scorer_argv"],
        dead_end_fingerprints=fx["dead_ends"],
        elapsed_wall_seconds=16200.0,
        effective_turns=18,
    )
    assert packed["schema_version"] == BENCH_CKPT_SCHEMA
    assert packed["score"] == 50.0
    assert packed["dead_end_count"] == 2
    assert packed["settled_effect_count"] == 3

    # Exact prefix stops at seq=3 and excludes seq=4.
    prefix_events, expected_hist_sha = extract_visible_history_prefix(
        fx["rollout"], turn_id="turn-003", seq=3
    )
    assert len(prefix_events) == 4
    assert packed["visible_history_sha256"] == expected_hist_sha

    verified = verify_bench_ckpt(ckpt_dir, expected_sha256=packed["checkpoint_sha256"])
    assert verified["ok"] is True
    assert verified["entity_archive_verified"] is True
    assert verified["score"] == 50.0

    # Double independent clean restore + Managed & Attached dual-mode isolation via qualify_checkpoint_joint.
    qual = qualify_local_bundle(
        ckpt_dir,
        packed["checkpoint_sha256"],
        (tmp_path / "qualify-out").resolve(),
    )
    assert qual["schema_version"] == BENCH_CKPT_QUALIFICATION_SCHEMA
    assert qual["passed"] is True
    assert qual["double_restore_score_match"] is True
    assert qual["captured_score"] == qual["restore_a_score"] == qual["restore_b_score"] == 50.0
    assert qual["dual_mode_isolated"] is True
    assert qual["historical_replay_blocked"] is True
    assert qual["sealed_checkpoint_unchanged"] is True


def test_summary_only_archives_and_tampering_are_rejected(tmp_path: Path) -> None:
    fx = _build_fixture_run(tmp_path / "src")

    # 1. Summary-only workspace (only evidence.json / summary.json) must be rejected.
    summary_ws = (tmp_path / "summary-only-ws").resolve()
    summary_ws.mkdir()
    (summary_ws / "evidence.json").write_text('{"files": 4}\n', encoding="utf-8")
    (summary_ws / "summary.json").write_text('{"score": 50.0}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="summary_only_archive_rejected"):
        pack_bench_ckpt(
            destination=(tmp_path / "bad-ckpt-1").resolve(),
            task_id="grid_turing_robot",
            stage="mid_plateau",
            workspace=summary_ws,
            external_state=fx["external_state"],
            rollout_path=fx["rollout"],
            turn_id="turn-003",
            seq=3,
            loopx_state=fx["loopx_state"],
            scorer_argv=fx["scorer_argv"],
        )

    # 2. Rollout missing exact (turn_id, seq) boundary must be rejected.
    bad_rollout = (tmp_path / "summary-rollout.jsonl").resolve()
    bad_rollout.write_text('{"summary": "no real rollout events"}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="summary_only_archive_rejected"):
        extract_visible_history_prefix(bad_rollout, turn_id="turn-003", seq=3)

    # 3. Byte tamper after sealing fails TS runtime.checkpoint_artifacts verification.
    ckpt_dir = (tmp_path / "tamper-ckpt").resolve()
    packed = pack_bench_ckpt(
        destination=ckpt_dir,
        task_id="grid_turing_robot",
        stage="mid_plateau",
        workspace=fx["workspace"],
        external_state=fx["external_state"],
        rollout_path=fx["rollout"],
        turn_id="turn-003",
        seq=3,
        loopx_state=fx["loopx_state"],
        scorer_argv=fx["scorer_argv"],
    )
    (ckpt_dir / "components" / "workspace" / "solver.py").write_text("# tampered\n", encoding="utf-8")
    with pytest.raises(Exception):
        verify_bench_ckpt(ckpt_dir, expected_sha256=packed["checkpoint_sha256"])


def test_lock_contention_and_historical_effect_replay_guards(tmp_path: Path) -> None:
    fx = _build_fixture_run(tmp_path / "src")
    ckpt_dir = (tmp_path / "ckpt").resolve()
    packed = pack_bench_ckpt(
        destination=ckpt_dir,
        task_id="vliw_kernel_optimization",
        stage="mid_plateau",
        workspace=fx["workspace"],
        external_state=fx["external_state"],
        rollout_path=fx["rollout"],
        turn_id="turn-003",
        seq=3,
        loopx_state=fx["loopx_state"],
        scorer_argv=fx["scorer_argv"],
    )
    clone = (tmp_path / "clone-1").resolve()
    restore_bench_ckpt(
        checkpoint_root=ckpt_dir,
        expected_sha256=packed["checkpoint_sha256"],
        destination=clone,
        mode="managed_runtime",
    )
    with clone_exclusive_lock(clone):
        with pytest.raises(RuntimeError, match="Clone lock contention"):
            with clone_exclusive_lock(clone):
                pass
    with pytest.raises(ValueError, match="historical_side_effect_replay_blocked"):
        assert_not_historical_effect_replay(clone, "eff-002")
    assert_not_historical_effect_replay(clone, "eff-fresh-004")


def test_abba_ablation_smoke_switches_compute_guard_and_fault_policy(tmp_path: Path) -> None:
    # 1. Explicit off parity and invalid switch combinations.
    assert CANONICAL_ABLATION_ARMS["arm0_baseline"].active_switches() == []
    assert CANONICAL_ABLATION_ARMS["arm1_auto_fold"].attribution_kind == "single_factor"
    assert CANONICAL_ABLATION_ARMS["arm3_meta_decision"].attribution_kind == "combined"
    with pytest.raises(ValueError, match="must keep all switches explicitly off"):
        ArmSwitchContract(
            arm_id="bad_base",
            label="Bad",
            attribution_kind="baseline",
            factors=(),
            fold_mode="high_watermark",
        )

    # 2. Local-subscription-only compute guard blocks external commercial API keys.
    with pytest.raises(ValueError, match="local_subscription_only_violation"):
        enforce_local_subscription_only({"OPENAI_API_KEY": "fixture-forbidden-key"}, local_subscription_only=True)
    with pytest.raises(ValueError, match="local_subscription_only_violation"):
        enforce_local_subscription_only({"ANTHROPIC_API_KEY": "fixture-forbidden-key"}, local_subscription_only=True)
    clean = enforce_local_subscription_only({"PATH": "/usr/bin:/bin"}, local_subscription_only=True)
    assert clean["enforced"] is True
    assert clean["billing_usd_policy"] == "unknown_for_fixed_subscription"

    # 3. Fault-only stop policy forbids plateau/dead-end aborts and catches true faults.
    with pytest.raises(ValueError, match="forbids aborting on normal exploration plateaus"):
        FaultStopPolicy(abort_on_plateau=True)
    policy = FaultStopPolicy()
    assert policy.process_hang_seconds is None
    assert policy.evaluate_fault(idle_seconds=86400, consecutive_scorer_crashes=0, consecutive_stale_blocker_turns=2) is None
    assert FaultStopPolicy(process_hang_seconds=1800).evaluate_fault(idle_seconds=1800) == "fault_process_hang"
    assert policy.evaluate_fault(consecutive_scorer_crashes=3) == "fault_scorer_crash"
    assert policy.evaluate_fault(consecutive_stale_blocker_turns=5) == "fault_stale_blocker_coma"

    # 4. Full deterministic <15m ABBA 4-arm ablation smoke from one checkpoint_sha256.
    fx = _build_fixture_run(tmp_path / "src")
    ckpt_dir = (tmp_path / "ckpt-smoke").resolve()
    packed = pack_bench_ckpt(
        destination=ckpt_dir,
        task_id="grid_turing_robot",
        stage="mid_plateau",
        workspace=fx["workspace"],
        external_state=fx["external_state"],
        rollout_path=fx["rollout"],
        turn_id="turn-003",
        seq=3,
        loopx_state=fx["loopx_state"],
        scorer_argv=fx["scorer_argv"],
        dead_end_fingerprints=fx["dead_ends"],
    )
    plan = build_abba_schedule(checkpoint_sha256=packed["checkpoint_sha256"], blocks=1)
    assert plan["total_slots"] == 12  # 3 treatments x 4 ABBA slots (A1, B1, B2, A2)
    assert [s["abba_position"] for s in plan["slots"][:4]] == ["A1", "B1", "B2", "A2"]

    ablation_out = (tmp_path / "ablation-smoke").resolve()
    summary = run_ckpt_ablation(
        checkpoint_root=ckpt_dir,
        expected_sha256=packed["checkpoint_sha256"],
        output_dir=ablation_out,
        local_subscription_only=True,
        env={"PATH": "/usr/bin:/bin"},
        evidence_tier="deterministic_smoke",
    )
    assert summary["schema_version"] == CKPT_ABLATION_SUMMARY_SCHEMA
    assert summary["evidence_tier"] == "deterministic_smoke"
    assert summary["driver_kind"] == "deterministic_smoke"
    assert summary["driver_name"] == "deterministic_smoke_arm_driver"
    assert summary["all_arms_control_plane_under_5pct"] is True
    assert set(summary["arms"]) == {
        "arm0_baseline",
        "arm1_auto_fold",
        "arm2_session_retrieval",
        "arm3_meta_decision",
    }
    assert summary["arms"]["arm0_baseline"]["billing_usd"] == "unknown"
    assert summary["arms"]["arm2_session_retrieval"]["dead_end_repeat_rate"] == 0.0
    assert summary["arms"]["arm0_baseline"]["dead_end_repeat_rate"] > 0.0
    assert (ablation_out / "ablation-summary.json").is_file()
    md_text = (ablation_out / "ablation-summary.md").read_text(encoding="utf-8")
    assert "`deterministic_smoke_arm_driver` (`deterministic_smoke`)" in md_text


def test_scorer_argv_relocation_source_removed_and_unrelocatable_rejection(tmp_path: Path) -> None:
    """Cover standalone args, key=value args, source-dir deletion before restore, and pre-pack rejection."""
    src_root = (tmp_path / "src-reloc").resolve()
    fx = _build_fixture_run(src_root)
    scorer_path = fx["external_state"] / "score_args.py"
    scorer_path.write_text(
        "import json, sys\n"
        "from pathlib import Path\n"
        "args = sys.argv[1:]\n"
        "cfg_path = None\n"
        "state_path = None\n"
        "i = 0\n"
        "while i < len(args):\n"
        "    tok = args[i]\n"
        "    if tok == '--config':\n"
        "        cfg_path = Path(args[i + 1])\n"
        "        i += 2\n"
        "    elif tok.startswith('--config='):\n"
        "        cfg_path = Path(tok.split('=', 1)[1])\n"
        "        i += 1\n"
        "    elif tok == '--state':\n"
        "        state_path = Path(args[i + 1])\n"
        "        i += 2\n"
        "    elif tok.startswith('--state='):\n"
        "        state_path = Path(tok.split('=', 1)[1])\n"
        "        i += 1\n"
        "    else:\n"
        "        i += 1\n"
        "bias = json.loads(cfg_path.read_text())['base']\n"
        "state = json.loads(state_path.read_text())\n"
        "score = round(float(bias) + float(state['bonus']) + 10.0, 4)\n"
        "print(json.dumps({'score': score, 'passed': True, 'metrics': {'cfg': str(cfg_path.resolve()), 'state': str(state_path.resolve())}}))\n",
        encoding="utf-8",
    )
    cfg_file = fx["external_state"] / "fixture.json"
    state_file = fx["workspace"] / "candidate_state.json"

    # 1. Pack both standalone (--config <path>) and joined (--config=<path>) forms.
    ckpt_split = (tmp_path / "ckpt-split-args").resolve()
    packed_split = pack_bench_ckpt(
        destination=ckpt_split,
        task_id="grid_turing_robot",
        stage="mid_plateau",
        workspace=fx["workspace"],
        external_state=fx["external_state"],
        rollout_path=fx["rollout"],
        turn_id="turn-003",
        seq=3,
        loopx_state=fx["loopx_state"],
        scorer_argv=[sys.executable, str(scorer_path), "--config", str(cfg_file), "--state", str(state_file)],
    )
    ckpt_joined = (tmp_path / "ckpt-joined-args").resolve()
    packed_joined = pack_bench_ckpt(
        destination=ckpt_joined,
        task_id="grid_turing_robot",
        stage="mid_plateau",
        workspace=fx["workspace"],
        external_state=fx["external_state"],
        rollout_path=fx["rollout"],
        turn_id="turn-003",
        seq=3,
        loopx_state=fx["loopx_state"],
        scorer_argv=[sys.executable, str(scorer_path), f"--config={cfg_file}", f"--state={state_file}"],
    )

    # 2. Pre-pack fail-closed rejection for un-relocatable external paths (before destination is created).
    outside_cfg = (tmp_path / "outside-fixture.json").resolve()
    outside_cfg.write_text(json.dumps({"base": 5.0}) + "\n", encoding="utf-8")
    bad_argvs = [
        [sys.executable, str(scorer_path), "--config", str(outside_cfg), "--state", str(state_file)],
        [sys.executable, str(scorer_path), f"--config={outside_cfg}", f"--state={state_file}"],
        [sys.executable, str(scorer_path), "--config=../../outside-fixture.json", f"--state={state_file}"],
        [sys.executable, str(scorer_path), "--config=~/outside-fixture.json", f"--state={state_file}"],
        [sys.executable, str(scorer_path), f"--config=file://{outside_cfg}", f"--state={state_file}"],
    ]
    for idx, bad_argv in enumerate(bad_argvs):
        bad_dst = (tmp_path / f"ckpt-bad-{idx}").resolve()
        with pytest.raises(ValueError, match="unrelocatable_scorer_arg"):
            pack_bench_ckpt(
                destination=bad_dst,
                task_id="grid_turing_robot",
                stage="mid_plateau",
                workspace=fx["workspace"],
                external_state=fx["external_state"],
                rollout_path=fx["rollout"],
                turn_id="turn-003",
                seq=3,
                loopx_state=fx["loopx_state"],
                scorer_argv=bad_argv,
            )
        assert not bad_dst.exists()

    # 3. Remove the entire original source directory BEFORE verifying and restoring so
    #    no clone can silently read files from the source tree.
    shutil.rmtree(src_root)
    assert not src_root.exists()

    for label, ckpt_dir, packed in (
        ("split", ckpt_split, packed_split),
        ("joined", ckpt_joined, packed_joined),
    ):
        verified = verify_bench_ckpt(ckpt_dir, expected_sha256=packed["checkpoint_sha256"])
        assert verified["ok"] is True
        template = verified["manifest"]["point_metadata"]["score_receipt"]["scorer_template_argv"]
        assert all(str(src_root) not in tok for tok in template)

        qual = qualify_local_bundle(
            ckpt_dir,
            packed["checkpoint_sha256"],
            (tmp_path / f"qual-{label}").resolve(),
        )
        assert qual["passed"] is True
        assert qual["double_restore_score_match"] is True
        assert qual["captured_score"] == qual["restore_a_score"] == qual["restore_b_score"] == 50.0

        # Prove scorer reads from the restored clone's own materialized paths, not any external/shared dir.
        from benchmark.runtime.bench_ckpt import _materialize_scorer_argv, _run_independent_scorer

        clone_dir = (tmp_path / f"isolated-probe-{label}").resolve()
        restored = restore_bench_ckpt(
            checkpoint_root=ckpt_dir,
            expected_sha256=packed["checkpoint_sha256"],
            destination=clone_dir,
            mode="managed_runtime",
        )
        mat_argv = _materialize_scorer_argv(
            template,
            workspace=Path(restored["workspace"]),
            external_state=Path(restored["external_state"]),
        )
        direct = _run_independent_scorer(
            mat_argv,
            workspace=Path(restored["workspace"]),
            external_state=Path(restored["external_state"]),
        )
        assert direct["metrics"]["cfg"] == str((Path(restored["external_state"]) / "fixture.json").resolve())
        assert direct["metrics"]["state"] == str((Path(restored["workspace"]) / "candidate_state.json").resolve())


def test_simulated_driver_cannot_emit_real_subscription_evidence_tier(tmp_path: Path) -> None:
    """Default, explicit, and wrapped smoke drivers must never emit long_horizon_real_subscription."""
    fx = _build_fixture_run(tmp_path / "src-tier")
    ckpt_dir = (tmp_path / "ckpt-tier").resolve()
    packed = pack_bench_ckpt(
        destination=ckpt_dir,
        task_id="grid_turing_robot",
        stage="mid_plateau",
        workspace=fx["workspace"],
        external_state=fx["external_state"],
        rollout_path=fx["rollout"],
        turn_id="turn-003",
        seq=3,
        loopx_state=fx["loopx_state"],
        scorer_argv=fx["scorer_argv"],
        dead_end_fingerprints=fx["dead_ends"],
    )

    two_arms = ("arm0_baseline", "arm1_auto_fold")
    for label, driver in (
        ("default", None),
        ("explicit", deterministic_smoke_arm_driver),
        ("partial", functools.partial(deterministic_smoke_arm_driver, turns=2)),
    ):
        out_dir = (tmp_path / f"ablation-reject-{label}").resolve()
        with pytest.raises(ValueError, match="evidence_tier_driver_mismatch"):
            run_ckpt_ablation(
                checkpoint_root=ckpt_dir,
                expected_sha256=packed["checkpoint_sha256"],
                output_dir=out_dir,
                arm_ids=two_arms,
                blocks=1,
                local_subscription_only=True,
                env={"PATH": "/usr/bin:/bin"},
                arm_driver=driver,
                evidence_tier="long_horizon_real_subscription",
            )
        assert not (out_dir / "ablation-summary.json").exists()
        assert not (out_dir / "ablation-summary.md").exists()

    # Direct summarize_ablation_results call must also refuse mislabeling smoke slot results.
    valid_smoke_dir = (tmp_path / "ablation-valid-smoke").resolve()
    smoke_summary = run_ckpt_ablation(
        checkpoint_root=ckpt_dir,
        expected_sha256=packed["checkpoint_sha256"],
        output_dir=valid_smoke_dir,
        arm_ids=two_arms,
        blocks=1,
        local_subscription_only=True,
        env={"PATH": "/usr/bin:/bin"},
        evidence_tier="deterministic_smoke",
    )
    verified = verify_bench_ckpt(ckpt_dir, expected_sha256=packed["checkpoint_sha256"])
    plan = build_abba_schedule(checkpoint_sha256=packed["checkpoint_sha256"], arm_ids=two_arms, blocks=1)
    with pytest.raises(ValueError, match="evidence_tier_driver_mismatch"):
        summarize_ablation_results(
            plan=plan,
            checkpoint_info=verified,
            slot_results=smoke_summary["slots"],
            evidence_tier="long_horizon_real_subscription",
        )

    # Positive control: an explicit non-smoke driver may emit long_horizon_real_subscription and is named in reports.
    def custom_local_subscription_driver(slot: dict, clone_info: dict, checkpoint_info: dict) -> dict:
        return {
            "status": "completed",
            "stop_reason": "completed_budget",
            "effective_turns": 1,
            "trajectory": [],
            "attempted_fingerprints": [f"real-{slot['arm_id']}-{slot['slot_index']}"],
            "final_score": float(clone_info["restored_score"]) + 1.0,
            "peak_score": float(clone_info["restored_score"]) + 1.0,
            "control_plane_seconds": 0.01,
            "total_wall_seconds": 10.0,
            "peak_context_tokens": 50000,
            "cold_prefill_tokens": 0,
            "cached_input_tokens": 40000,
            "uncached_input_tokens": 10000,
            "output_tokens": 2000,
            "billing_usd": "unknown",
            "driver_kind": "local_subscription_driver",
            "driver_name": "custom_local_subscription_driver",
            "anomalies": [],
        }

    setattr(custom_local_subscription_driver, "_bench_driver_kind", "local_subscription_driver")
    real_out = (tmp_path / "ablation-custom-real").resolve()
    real_summary = run_ckpt_ablation(
        checkpoint_root=ckpt_dir,
        expected_sha256=packed["checkpoint_sha256"],
        output_dir=real_out,
        arm_ids=two_arms,
        blocks=1,
        local_subscription_only=True,
        env={"PATH": "/usr/bin:/bin"},
        arm_driver=custom_local_subscription_driver,
        evidence_tier="long_horizon_real_subscription",
    )
    assert real_summary["evidence_tier"] == "long_horizon_real_subscription"
    assert real_summary["driver_kind"] == "local_subscription_driver"
    assert real_summary["driver_name"] == "custom_local_subscription_driver"
    real_md = (real_out / "ablation-summary.md").read_text(encoding="utf-8")
    assert "`custom_local_subscription_driver` (`local_subscription_driver`)" in real_md


def test_long_horizon_manifest_and_cli_entrypoints(tmp_path: Path) -> None:
    manifest = build_long_horizon_study_manifest()
    assert manifest["compute_boundary"]["local_subscription_only"] is True
    assert manifest["fault_only_stop_policy"]["abort_on_plateau"] is False
    assert len(manifest["stepped_milestones"]) == 3
    for task_id in ("grid_turing_robot", "vliw_kernel_optimization", "ffmpeg_deterministic_opt"):
        req = build_one_click_capture_request(task_id=task_id)
        assert req["trigger"] == "fresh_replan"
        assert req["controller_handoff"] is True
        assert req["native_session"] is True
        assert req["loopx_state"] is True
        assert req["evaluation_opportunity"] is True
        assert req["point_metadata"]["timeout_seconds"] == 43200

    repo_manifest = (
        Path(__file__).resolve().parents[1]
        / "edgebench"
        / "studies"
        / "ckpt-12h-abba-ablation"
        / "manifest.v0.json"
    )
    loaded = load_study_manifest(repo_manifest)
    assert loaded == manifest

    # Verify CLI smoke invocations for bench_ckpt and qualify_checkpoint_joint --local-bundle.
    fx = _build_fixture_run(tmp_path / "cli-src")
    ckpt_dir = (tmp_path / "cli-ckpt").resolve()
    pack_proc = subprocess.run(
        [
            sys.executable, "-m", "benchmark.runtime.bench_ckpt", "pack",
            "--destination", str(ckpt_dir),
            "--task-id", "ffmpeg_deterministic_opt",
            "--stage", "early_baseline",
            "--workspace", str(fx["workspace"]),
            "--external-state", str(fx["external_state"]),
            "--rollout-path", str(fx["rollout"]),
            "--turn-id", "turn-003",
            "--seq", "3",
            "--loopx-state", str(fx["loopx_state"]),
            "--scorer-argv-json", json.dumps(fx["scorer_argv"]),
            "--dead-end-fingerprint", "dead-end-v1",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    packed = json.loads(pack_proc.stdout)
    qual_proc = subprocess.run(
        [
            sys.executable, "-m", "benchmark.tests.qualify_checkpoint_joint",
            "--local-bundle", str(ckpt_dir),
            "--expected-sha256", packed["checkpoint_sha256"],
            "--output", str((tmp_path / "cli-qual").resolve()),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    qual = json.loads(qual_proc.stdout)
    assert qual["passed"] is True
    assert qual["double_restore_score_match"] is True


def test_native_codex_ordinal_rollout_prefix_extraction(tmp_path: Path) -> None:
    """Native Codex rollouts use top-level ordinal + payload.turn_id on turn boundary events."""
    rollout = (tmp_path / "codex-native-rollout.jsonl").resolve()
    events = [
        {"timestamp": "2026-11-08T07:03:39Z", "ordinal": 0, "type": "session_meta", "payload": {"session_id": "s1"}},
        {"timestamp": "2026-11-08T07:04:00Z", "ordinal": 1, "type": "response_item", "payload": {"role": "assistant"}},
        {
            "timestamp": "2026-11-08T13:15:30Z",
            "ordinal": 2,
            "type": "event_msg",
            "payload": {"type": "task_complete", "turn_id": "turn-real-001", "root_turn_id": "turn-real-001"},
        },
        {"timestamp": "2026-11-08T13:16:00Z", "ordinal": 3, "type": "response_item", "payload": {"role": "user"}},
    ]
    rollout.write_text("".join(json.dumps(e) + "\n" for e in events), encoding="utf-8")

    prefix, sha = extract_visible_history_prefix(rollout, turn_id="turn-real-001", seq=2)
    assert len(prefix) == 3
    assert prefix[-1]["ordinal"] == 2
    assert len(sha) == 64

    with pytest.raises(ValueError, match="summary_only_archive_rejected"):
        extract_visible_history_prefix(rollout, turn_id="turn-missing", seq=2)


@pytest.mark.parametrize("payload", [
    {"type": "task_started", "turn_id": "t"},
    {"type": "task_complete", "root_turn_id": "t"},
    {"type": "turn_aborted", "turn_id": "t"},
])
def test_native_cut_requires_completed_turn(tmp_path: Path, payload: dict) -> None:
    source = tmp_path / "session.jsonl"
    source.write_text(json.dumps({"type": "event_msg", "ordinal": 0, "payload": payload}))
    with pytest.raises(ValueError, match="requires task_complete"):
        extract_visible_history_prefix(source, turn_id="t", seq=0)


def test_native_cut_rejects_missing_ordinal(tmp_path: Path) -> None:
    source = tmp_path / "session.jsonl"
    event = {"type": "event_msg", "ordinal": 1, "payload": {"type": "task_complete", "turn_id": "t"}}
    source.write_text(json.dumps(event))
    with pytest.raises(ValueError, match="contiguous"):
        extract_visible_history_prefix(source, turn_id="t", seq=1)


def test_embedded_worker_journals_and_dual_replay(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from benchmark.runtime import bench_ckpt

    fx = _build_fixture_run(tmp_path / "src")
    authority = fx["loopx_state"] / "terminal_authority"
    journals = authority / "goals" / "example" / "turns"
    journals.mkdir(parents=True)
    checkpoint = tmp_path / "bundle"

    def pack():
        return pack_bench_ckpt(
            destination=checkpoint, task_id="grid_turing_robot", stage="mid_plateau",
            workspace=fx["workspace"], external_state=fx["external_state"],
            rollout_path=fx["rollout"], turn_id="turn-003", seq=3,
            loopx_state=fx["loopx_state"], scorer_argv=fx["scorer_argv"],
            dead_end_fingerprints=fx["dead_ends"],
        )

    marker = authority / "benchmark-pending-turn.json"
    marker.write_text("{}")
    with pytest.raises(ValueError, match="pending benchmark"):
        pack()
    marker.unlink()
    for i in range(1, 4):
        key = f"turn-{i}"
        effect = f"eff-{i:03d}"
        journal = {
            "turn_key": key, "status": "committed", "quota_spend": {"appended": True},
            "receipt": {"ok": True, "turn_key": key, "settlement_effect_id": effect},
            "plan": {"transaction": {"settlement_plan": {"identity": {"effect_id": effect}}}},
        }
        path = journals / f"{key}.json"
        path.write_text(json.dumps(journal))

    path.write_text(json.dumps(dict(journal, status="in_progress")))
    with pytest.raises(ValueError, match="uncommitted"):
        pack()
    path.write_text(json.dumps(dict(journal, turn_key="another")))
    with pytest.raises(ValueError, match="receipt mismatch"):
        pack()
    path.write_text(json.dumps(journal))
    quota = fx["loopx_state"] / "quota.json"
    original = quota.read_bytes()
    quota.write_text(json.dumps({"settled_effect_ids": ["eff-001", "eff-002", "placeholder"]}))
    with pytest.raises(ValueError, match="settlement coverage"):
        pack()
    quota.write_bytes(original)
    raw = fx["external_state"] / "terminal_sessions" / "worker.jsonl"
    raw.parent.mkdir()
    events = fx["rollout"].read_bytes().splitlines(keepends=True)
    raw.write_bytes(b"".join(events))
    with pytest.raises(ValueError, match="outside the visible history"):
        pack()
    raw.write_bytes(b"".join(events[:4]))
    sealed = pack()

    def drop_last_attached(clone_dir: Path, effect_id: str) -> None:
        if clone_dir.name == "restore-b-attached" and effect_id == "eff-003":
            return
        assert_not_historical_effect_replay(clone_dir, effect_id)

    monkeypatch.setattr(bench_ckpt, "assert_not_historical_effect_replay", drop_last_attached)
    with pytest.raises(RuntimeError, match="replay was not rejected"):
        qualify_local_bundle(checkpoint, sealed["checkpoint_sha256"], tmp_path / "qualify")


def test_active_compute_accounting_excludes_wait_pause_retry_and_judge() -> None:
    """Wall time inflated by quota wait, retry backoff, and judge scoring cannot meet the 8h active floor."""
    slot_short = {
        "total_wall_seconds": 33000.0,
        "execution_intervals": [
            {"kind": "control_plane", "start_s": 0.0, "end_s": 20.0},
            {"kind": "active_compute", "start_s": 20.0, "end_s": 7220.0},
            {"kind": "quota_wait", "start_s": 7220.0, "end_s": 31220.0},
            {"kind": "retry_backoff", "start_s": 31220.0, "end_s": 31520.0},
            {"kind": "pause", "start_s": 31520.0, "end_s": 31820.0},
            {"kind": "judge_scoring", "start_s": 31820.0, "end_s": 33000.0},
        ],
    }
    acct = compute_active_compute_accounting(
        slot_short, min_active_compute_seconds=FORMAL_ABBA_SLOT_MIN_ACTIVE_SECONDS
    )
    assert acct["active_compute_verified"] is True
    assert acct["active_compute_seconds"] == 7200.0
    assert acct["excluded_wait_seconds"] == 24000.0
    assert acct["excluded_retry_seconds"] == 300.0
    assert acct["excluded_pause_seconds"] == 300.0
    assert acct["excluded_judge_seconds"] == 1180.0
    assert acct["excluded_non_active_seconds"] == 25780.0
    assert acct["control_plane_seconds"] == 20.0
    assert acct["active_budget_met"] is False

    # Omitted active_compute_seconds must never fall back to total_wall_seconds.
    unreported = compute_active_compute_accounting(
        {"total_wall_seconds": 50000.0, "control_plane_seconds": 10.0},
        min_active_compute_seconds=FORMAL_ABBA_SLOT_MIN_ACTIVE_SECONDS,
    )
    assert unreported["active_compute_verified"] is False
    assert unreported["active_compute_seconds"] is None
    assert unreported["active_budget_met"] is False

    # Overlapping intervals and unknown interval kinds must fail closed.
    with pytest.raises(ValueError, match="non-overlapping"):
        compute_active_compute_accounting({
            "execution_intervals": [
                {"kind": "active_compute", "start_s": 0.0, "end_s": 100.0},
                {"kind": "judge_scoring", "start_s": 90.0, "end_s": 120.0},
            ]
        })
    with pytest.raises(ValueError, match="must be one of"):
        compute_active_compute_accounting({
            "execution_intervals": [{"kind": "mystery", "start_s": 0.0, "end_s": 10.0}]
        })


def test_evaluate_auto_fold_high_watermark_mirrors_settlement_gate() -> None:
    """Auto Fold high-watermark requires both >=ratio usage and a committed tool-trust revert anchor."""
    below = evaluate_auto_fold_high_watermark(
        context_tokens=105576,
        context_window=475000,
        high_watermark_ratio=0.75,
        revert_anchor_committed=True,
        revert_anchor_trust_level="tool",
        receipt_sha256="sha256:abc",
    )
    assert below["watermark_crossed"] is False
    assert below["activated"] is False
    assert below["decision"] == "retain_native_keep_raw"
    assert below["fallback_reason"] == "context_below_high_watermark"
    assert below["threshold_tokens"] == 356250

    above_no_anchor = evaluate_auto_fold_high_watermark(
        context_tokens=368048,
        context_window=475000,
        high_watermark_ratio=0.75,
        revert_anchor_committed=False,
        revert_anchor_trust_level="tool",
        receipt_sha256="sha256:def",
    )
    assert above_no_anchor["watermark_crossed"] is True
    assert above_no_anchor["activated"] is False
    assert above_no_anchor["fallback_reason"] == "missing_revert_anchor"

    above_already_reverted = evaluate_auto_fold_high_watermark(
        context_tokens=368048,
        context_window=475000,
        high_watermark_ratio=0.75,
        revert_anchor_committed=True,
        revert_anchor_trust_level="tool",
        reverted_before_turn_id="turn-50",
        receipt_sha256="sha256:def",
    )
    assert above_already_reverted["activated"] is False
    assert above_already_reverted["fallback_reason"] == "missing_revert_anchor"

    committed = evaluate_auto_fold_high_watermark(
        context_tokens=368048,
        context_window=475000,
        high_watermark_ratio=0.75,
        revert_anchor_committed=True,
        revert_anchor_trust_level="tool",
        receipt_sha256="sha256:fold-receipt-1098",
    )
    assert committed["watermark_crossed"] is True
    assert committed["activated"] is True
    assert committed["decision"] == "committed"
    assert committed["fallback_reason"] is None

    # Unconfigured watermarks (both None) must fail closed instead of marking watermark crossed.
    with pytest.raises(ValueError, match="at least one of high_watermark_ratio or high_watermark_tokens"):
        evaluate_auto_fold_high_watermark(
            context_tokens=368048,
            context_window=475000,
            high_watermark_ratio=None,
            high_watermark_tokens=None,
            revert_anchor_committed=True,
            revert_anchor_trust_level="tool",
            receipt_sha256="sha256:r",
        )


def test_select_highest_headroom_subscription_fail_closed_and_ranking() -> None:
    now = 1797910700.0
    snapshot = {
        "desktop_unchanged": True,
        "observed_at": now - 5.0,
        "accounts": [
            {"slot": "a", "availability": "available", "plan_type": "pro", "primary_used": 97, "secondary_used": None, "observed_at": now - 10.0},
            {"slot": "b", "availability": "plan_ineligible", "plan_type": "free", "primary_used": 1, "secondary_used": None, "observed_at": now - 9.0},
            {"slot": "c", "availability": "available", "plan_type": "pro", "primary_used": 18, "secondary_used": 25, "observed_at": now - 8.0},
            {"slot": "d", "availability": "available", "plan_type": "pro", "primary_used": 74, "secondary_used": None, "observed_at": now - 7.0},
        ],
    }
    choice = select_highest_headroom_subscription(snapshot, now=now)
    assert choice["slot"] == "c"
    assert choice["remaining_percent"] == 75.0
    assert choice["remaining_tokens"] is None
    assert choice["billing_usd"] == "unknown"
    assert choice["desktop_unchanged"] is True

    # Stale snapshot must fail closed.
    with pytest.raises(ValueError, match="no_verified_pro_subscription_available"):
        select_highest_headroom_subscription(snapshot, now=now + 300.0)

    # Desktop mutation or unverified desktop_unchanged must fail closed.
    with pytest.raises(ValueError, match="desktop_unchanged must be verified true"):
        select_highest_headroom_subscription({**snapshot, "desktop_unchanged": False}, now=now)
    omitted_desktop = {k: v for k, v in snapshot.items() if k != "desktop_unchanged"}
    with pytest.raises(ValueError, match="desktop_unchanged must be verified true"):
        select_highest_headroom_subscription(omitted_desktop, now=now)

    # All Pro slots exhausted/unknown must fail closed.
    unavailable = {
        "desktop_unchanged": True,
        "observed_at": now,
        "accounts": [
            {"slot": "a", "availability": "exhausted", "plan_type": "pro", "primary_used": 100, "observed_at": now},
            {"slot": "b", "availability": "plan_ineligible", "plan_type": "free", "primary_used": 1, "observed_at": now},
            {"slot": "c", "availability": "unknown", "plan_type": None, "primary_used": None, "observed_at": now},
        ],
    }
    with pytest.raises(ValueError, match="no_verified_pro_subscription_available"):
        select_highest_headroom_subscription(unavailable, now=now)


def test_formal_8h_budget_mechanism_activation_and_3d_control_overhead() -> None:
    manifest = build_long_horizon_study_manifest()
    policy = manifest["formal_abba_active_compute_policy"]
    assert policy["min_active_seconds_per_slot"] == FORMAL_ABBA_SLOT_MIN_ACTIVE_SECONDS == 28800
    assert policy["min_active_seconds_per_abba_block"] == FORMAL_ABBA_BLOCK_MIN_ACTIVE_SECONDS == 115200

    ckpt_sha = "a" * 64
    plan = build_abba_schedule(checkpoint_sha256=ckpt_sha, arm_ids=["arm0_baseline", "arm1_auto_fold"])
    ckpt_info = {"task_id": "vliw_kernel_optimization", "stage": "deep_high_context", "score": 1098.0, "dead_end_fingerprints": []}

    def _slot_row(slot: dict, *, active_s: float, activated: bool | None, with_3d: bool) -> dict:
        row = {
            "slot_index": slot["slot_index"],
            "pair_id": slot["pair_id"],
            "abba_position": slot["abba_position"],
            "arm_id": slot["arm_id"],
            "restore_mode": slot["restore_mode"],
            "driver_kind": "custom_external_driver",
            "driver_name": "real_subscription_driver",
            "effective_turns": 20,
            "attempted_fingerprints": ["fp-1"],
            "peak_score": 1090.0 if slot["arm_id"] == "arm1_auto_fold" else 1098.0,
            "final_score": 1090.0 if slot["arm_id"] == "arm1_auto_fold" else 1098.0,
            "total_wall_seconds": active_s + 3600.0,
            "execution_intervals": [
                {"kind": "control_plane", "start_s": 0.0, "end_s": 100.0},
                {"kind": "active_compute", "start_s": 100.0, "end_s": 100.0 + active_s},
                {"kind": "quota_wait", "start_s": 100.0 + active_s, "end_s": 3100.0 + active_s},
                {"kind": "judge_scoring", "start_s": 3100.0 + active_s, "end_s": 3600.0 + active_s},
            ],
            "mechanism_activation": {
                "activated": activated,
                "triggered_count": 1 if activated else 0,
                "fallback_reasons": [] if activated is not False else ["context_below_high_watermark"],
                "receipts": ["sha256:r1"] if activated else [],
            },
            "peak_context_tokens": 368048,
            "billing_usd": "unknown",
        }
        if with_3d:
            row.update(
                total_tool_calls=200,
                control_plane_tool_calls=4,
                total_context_tokens=1_000_000,
                control_plane_context_tokens=20_000,
            )
        return row

    # Case 1: short 7200s active run & unactivated Auto Fold -> formal_eligible must be False.
    short_rows = [
        _slot_row(s, active_s=7200.0, activated=None if s["arm_id"] == "arm0_baseline" else False, with_3d=False)
        for s in plan["slots"]
    ]
    short_summary = summarize_ablation_results(
        plan=plan,
        checkpoint_info=ckpt_info,
        slot_results=short_rows,
        evidence_tier="long_horizon_real_subscription",
    )
    assert short_summary["all_pairs_formal_eligible"] is False
    assert short_summary["abba_pairs"][0]["formal_active_budget_met"] is False
    assert short_summary["abba_pairs"][0]["treatment_mechanism_activated"] is False
    notes = {c["note"] for c in short_summary["counterexamples"]}
    assert "short_active_compute_diagnostic_only" in notes
    assert "treatment_mechanism_unactivated" in notes
    # Missing tool/context telemetry must remain unknown (None), never 0%.
    d3_short = short_summary["arms"]["arm1_auto_fold"]["control_plane_3d_overhead"]
    assert d3_short["tool_calls"]["ratio"] is None
    assert d3_short["context_tokens"]["ratio"] is None
    assert d3_short["all_three_verified_under_5pct"] is False
    assert set(d3_short["unknown_dimensions"]) == {"tool_calls", "context_tokens"}

    # Case 2: full 28800s active slots + activated Auto Fold + verified 3D <5% overhead.
    formal_rows = [
        _slot_row(s, active_s=28800.0, activated=None if s["arm_id"] == "arm0_baseline" else True, with_3d=True)
        for s in plan["slots"]
    ]
    formal_summary = summarize_ablation_results(
        plan=plan,
        checkpoint_info=ckpt_info,
        slot_results=formal_rows,
        evidence_tier="long_horizon_real_subscription",
    )
    assert formal_summary["all_pairs_formal_eligible"] is True
    assert formal_summary["higher_is_better"] is False
    assert formal_summary["metric_direction"] == "lower_is_better"
    assert formal_summary["abba_pairs"][0]["abba_paired_net_gain"] == 8.0
    assert formal_summary["counterexamples"] == []
    assert formal_summary["abba_pairs"][0]["formal_eligible"] is True
    assert formal_summary["abba_pairs"][0]["treatment_mechanism_activated"] is True
    assert formal_summary["all_arms_control_plane_3d_verified_under_5pct"] is True
    assert formal_summary["arms"]["arm1_auto_fold"]["min_slot_active_compute_seconds"] == 28800.0
    assert formal_summary["arms"]["arm1_auto_fold"]["control_plane_3d_overhead"]["tool_calls"]["ratio"] == 0.02
    assert formal_summary["arms"]["arm1_auto_fold"]["control_plane_3d_overhead"]["context_tokens"]["ratio"] == 0.02

    # Case 3: Passing a lower min_active_compute_seconds on long_horizon_real_subscription
    # still cannot grant formal_eligible to <28800s runs.
    override_short = summarize_ablation_results(
        plan=plan,
        checkpoint_info=ckpt_info,
        slot_results=[
            _slot_row(s, active_s=7200.0, activated=None if s["arm_id"] == "arm0_baseline" else True, with_3d=True)
            for s in plan["slots"]
        ],
        evidence_tier="long_horizon_real_subscription",
        min_active_compute_seconds=0,
    )
    assert override_short["all_pairs_formal_eligible"] is False
    assert override_short["abba_pairs"][0]["formal_active_budget_met"] is False
    assert override_short["abba_pairs"][0]["formal_eligible"] is False

    # Case 4: Zero active compute (pure quota_wait) must keep 3D wall_seconds overhead unknown (None),
    # never falling back to inflated total_wall_seconds.
    zero_active_rows = [
        _slot_row(s, active_s=0.0, activated=None if s["arm_id"] == "arm0_baseline" else False, with_3d=True)
        for s in plan["slots"]
    ]
    zero_active_summary = summarize_ablation_results(
        plan=plan,
        checkpoint_info=ckpt_info,
        slot_results=zero_active_rows,
        evidence_tier="long_horizon_real_subscription",
    )
    d3_zero = zero_active_summary["arms"]["arm1_auto_fold"]["control_plane_3d_overhead"]
    assert d3_zero["wall_seconds"]["ratio"] is None
    assert d3_zero["wall_seconds"]["under_5pct"] is None
    assert "wall_seconds" in d3_zero["unknown_dimensions"]
    assert d3_zero["all_three_verified_under_5pct"] is False

    # Case 5: auto_fold_observation flows through summarize_ablation_results and overrides
    # unverified activation when the watermark gate fails closed.
    obs_rows = [
        {
            **_slot_row(s, active_s=28800.0, activated=None, with_3d=True),
            "mechanism_activation": {},
            "auto_fold_observation": (
                {
                    "context_tokens": 105576,
                    "context_window": 475000,
                    "high_watermark_ratio": 0.75,
                    "revert_anchor_committed": True,
                    "revert_anchor_trust_level": "tool",
                    "receipt_sha256": "sha256:r-below",
                }
                if s["arm_id"] == "arm1_auto_fold"
                else None
            ),
        }
        for s in plan["slots"]
    ]
    obs_summary = summarize_ablation_results(
        plan=plan,
        checkpoint_info=ckpt_info,
        slot_results=obs_rows,
        evidence_tier="long_horizon_real_subscription",
    )
    assert obs_summary["abba_pairs"][0]["treatment_mechanism_activated"] is False
    assert obs_summary["abba_pairs"][0]["formal_eligible"] is False
    assert any(c["note"] == "treatment_mechanism_unactivated" for c in obs_summary["counterexamples"])


def test_select_slot_cli_and_run_ckpt_ablation_subscription_wiring(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from benchmark.runtime import ckpt_ablation
    import time

    now = time.time()
    snapshot_path = tmp_path / "allowance.json"
    snapshot_payload = {
        "desktop_unchanged": True,
        "observed_at": now - 2.0,
        "accounts": [
            {"slot": "a", "availability": "available", "plan_type": "pro", "primary_used": 90, "secondary_used": None, "observed_at": now - 2.0},
            {"slot": "c", "availability": "available", "plan_type": "pro", "primary_used": 20, "secondary_used": None, "observed_at": now - 2.0},
        ],
    }
    snapshot_path.write_text(json.dumps(snapshot_payload), encoding="utf-8")

    rc = ckpt_ablation.main(["select-slot", "--snapshot", str(snapshot_path)])
    assert rc == 0
    selected = json.loads(capsys.readouterr().out)
    assert selected["slot"] == "c"
    assert selected["remaining_percent"] == 80.0
    assert selected["remaining_tokens"] is None
    assert selected["billing_usd"] == "unknown"

    fx = _build_fixture_run(tmp_path / "src")
    ckpt_dir = tmp_path / "ckpt"
    sealed = pack_bench_ckpt(
        destination=ckpt_dir,
        task_id="grid_turing_robot",
        stage="mid_plateau",
        workspace=fx["workspace"],
        external_state=fx["external_state"],
        rollout_path=fx["rollout"],
        turn_id="turn-003",
        seq=3,
        loopx_state=fx["loopx_state"],
        scorer_argv=fx["scorer_argv"],
        dead_end_fingerprints=fx["dead_ends"],
    )
    summary = run_ckpt_ablation(
        checkpoint_root=ckpt_dir,
        expected_sha256=sealed["checkpoint_sha256"],
        output_dir=tmp_path / "ablation-out",
        arm_ids=["arm0_baseline", "arm1_auto_fold"],
        env={"PATH": "/usr/bin:/bin"},
        subscription_snapshot=snapshot_payload,
    )
    assert summary["subscription_selection"]["slot"] == "c"
    assert summary["subscription_selection"]["desktop_unchanged"] is True


def test_metric_direction_lower_is_better_and_conflict_guards() -> None:
    ckpt_sha = "b" * 64
    plan = build_abba_schedule(checkpoint_sha256=ckpt_sha, arm_ids=["arm0_baseline", "arm1_auto_fold"])

    # 1. VLIW regression (1098 -> 1110 cycles) must be negative gain and recorded as counterexample.
    vliw_ckpt = {"task_id": "vliw_kernel_optimization", "stage": "deep_high_context", "score": 1098.0}
    assert resolve_metric_direction(vliw_ckpt) == (False, "lower_is_better")
    reg_rows = [
        {
            "slot_index": s["slot_index"],
            "pair_id": s["pair_id"],
            "abba_position": s["abba_position"],
            "arm_id": s["arm_id"],
            "restore_mode": s["restore_mode"],
            "driver_kind": "custom_external_driver",
            "driver_name": "real_subscription_driver",
            "effective_turns": 10,
            "attempted_fingerprints": ["fp-reg"],
            "peak_score": 1110.0 if s["arm_id"] == "arm1_auto_fold" else 1098.0,
            "final_score": 1110.0 if s["arm_id"] == "arm1_auto_fold" else 1098.0,
            "active_compute_seconds": 28800.0,
            "control_plane_seconds": 50.0,
            "total_wall_seconds": 28900.0,
            "mechanism_activation": {"activated": None if s["arm_id"] == "arm0_baseline" else True, "triggered_count": 1},
            "billing_usd": "unknown",
        }
        for s in plan["slots"]
    ]
    reg_summary = summarize_ablation_results(
        plan=plan,
        checkpoint_info=vliw_ckpt,
        slot_results=reg_rows,
        evidence_tier="long_horizon_real_subscription",
    )
    assert reg_summary["higher_is_better"] is False
    assert reg_summary["metric_direction"] == "lower_is_better"
    assert reg_summary["arms"]["arm1_auto_fold"]["mean_peak_post_ckpt_delta"] == -12.0
    assert reg_summary["abba_pairs"][0]["abba_paired_net_gain"] == -12.0
    assert any(c["note"] == "non_positive_post_ckpt_gain_retained" for c in reg_summary["counterexamples"])

    # 2. Grid entity checkpoint declaring metric_unit='total_score_lower_is_better' scores reductions positively.
    grid_ckpt = {
        "task_id": "grid_turing_robot",
        "stage": "mid_plateau",
        "score": 2189.0,
        "metric_unit": "total_score_lower_is_better",
    }
    assert resolve_metric_direction(grid_ckpt) == (False, "lower_is_better")
    grid_rows = [
        {
            **row,
            "peak_score": 2150.0 if row["arm_id"] == "arm1_auto_fold" else 2180.0,
            "final_score": 2150.0 if row["arm_id"] == "arm1_auto_fold" else 2180.0,
        }
        for row in reg_rows
    ]
    grid_summary = summarize_ablation_results(
        plan=plan,
        checkpoint_info=grid_ckpt,
        slot_results=grid_rows,
        evidence_tier="long_horizon_real_subscription",
    )
    assert grid_summary["higher_is_better"] is False
    assert grid_summary["abba_pairs"][0]["baseline_mean_delta"] == 9.0
    assert grid_summary["abba_pairs"][0]["treatment_mean_delta"] == 39.0
    assert grid_summary["abba_pairs"][0]["abba_paired_net_gain"] == 30.0
    assert grid_summary["counterexamples"] == []

    # 3. Conflicting explicit higher_is_better or invalid direction must fail closed.
    with pytest.raises(ValueError, match="metric_direction_conflict"):
        resolve_metric_direction(grid_ckpt, higher_is_better=True)
    with pytest.raises(ValueError, match="metric_direction_conflict"):
        resolve_metric_direction({"task_id": "grid_turing_robot", "higher_is_better": True, "metric_unit": "cycles_lower_is_better"})
    with pytest.raises(ValueError, match="higher_is_better must be a boolean"):
        resolve_metric_direction(vliw_ckpt, higher_is_better="false")  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="metric_direction must be"):
        resolve_metric_direction({"task_id": "grid_turing_robot", "metric_direction": "sideways"})


def test_arm_switch_contract_reuses_real_worker_and_core_product_owners(tmp_path: Path) -> None:
    from benchmark.runtime.codex import (
        Execution,
        LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV,
        LOOPX_BENCHMARK_SEMANTIC_UNIT_FOLD_ENV,
    )
    from benchmark.runtime.worker import turn_command

    base_env = {
        "LOOPX_CLI": "loopx",
        "LOOPX_REGISTRY": str(tmp_path / "registry.json"),
        "LOOPX_RUNTIME_ROOT": str(tmp_path / "runtime"),
        "LOOPX_PROJECT": str(tmp_path / "project"),
        "LOOPX_GOAL_ID": "g-ablation",
        "LOOPX_AGENT_ID": "a-ablation",
        "REASONING_EFFORT": "high",
        "CODEX_BIN": "codex",
        "MODEL_NAME": "gpt-test",
    }

    # 1. Baseline: all switches explicitly off on real TS/Python owners.
    b0 = CANONICAL_ABLATION_ARMS["arm0_baseline"].resolve_worker_runtime_binding()
    assert b0["worker_cli_runnable"] is True
    assert b0["worker_env"] == {LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV: "off"}
    assert b0["core_execution_config"]["active"] is False
    assert b0["core_execution_config"]["fold_mode"] == "off"
    assert b0["context_strategy_config"] == {"mode": "off", "enabled": False}
    assert b0["machine_config_requirements"] == []
    assert b0["unwired_or_always_on_factors"] == {}

    # 2. arm1_auto_fold: verified end-to-end through TS turn_driver.execution_config.resolve
    #    and real benchmark/runtime/worker.py::turn_command CLI flag emission.
    b1 = CANONICAL_ABLATION_ARMS["arm1_auto_fold"].resolve_worker_runtime_binding()
    assert b1["worker_cli_runnable"] is True
    assert LOOPX_BENCHMARK_SEMANTIC_UNIT_FOLD_ENV in b1["worker_env"]
    assert b1["worker_env"][LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV] == "off"
    assert b1["core_execution_config"]["active"] is True
    assert b1["core_execution_config"]["fold_mode"] == "high_watermark"
    assert b1["core_execution_config"]["semantic_unit_fold"]["high_watermark_ratio"] == 0.75
    assert b1["context_strategy_config"] == {"mode": "off", "enabled": False}
    env1 = {**base_env, **b1["worker_env"]}
    exec1 = Execution(
        mode="turn",
        context="resume",
        sandbox="workspace-write",
        validation_command=("python3", "-c", "pass"),
        semantic_unit_fold_json=env1[LOOPX_BENCHMARK_SEMANTIC_UNIT_FOLD_ENV],
        context_strategy_mode=env1[LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV],
    )
    cmd1 = turn_command(env1, exec1, "turn-arm1")
    assert "--semantic-unit-fold-json" in cmd1
    fold_arg = json.loads(cmd1[cmd1.index("--semantic-unit-fold-json") + 1])
    assert fold_arg == {"enabled": True, "high_watermark_ratio": 0.75, "mode": "high_watermark"}
    assert cmd1[cmd1.index("--context-strategy-mode") + 1] == "off"

    # 3. arm3b_selective_reset_only: verified end-to-end through real context_strategy + worker.py.
    b3b = CANONICAL_ABLATION_ARMS["arm3b_selective_reset_only"].resolve_worker_runtime_binding()
    assert b3b["worker_cli_runnable"] is True
    assert b3b["worker_env"] == {LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV: "auto"}
    assert b3b["core_execution_config"]["active"] is False
    assert b3b["context_strategy_config"] == {"mode": "auto", "enabled": True}
    env3b = {**base_env, **b3b["worker_env"]}
    exec3b = Execution(
        mode="turn",
        context="resume",
        sandbox="workspace-write",
        validation_command=("python3", "-c", "pass"),
        context_strategy_mode=env3b[LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV],
    )
    cmd3b = turn_command(env3b, exec3b, "turn-arm3b")
    assert "--semantic-unit-fold-json" not in cmd3b
    assert cmd3b[cmd3b.index("--context-strategy-mode") + 1] == "auto"

    # 4. Non-CLI-only or always-on factors must surface explicitly instead of running silent no-ops.
    b2b = CANONICAL_ABLATION_ARMS["arm2b_turn_memory_only"].resolve_worker_runtime_binding()
    assert b2b["worker_cli_runnable"] is False
    assert b2b["machine_config_requirements"] == ["turn_memory"]
    assert b2b["unwired_or_always_on_factors"] == {}

    b3a = CANONICAL_ABLATION_ARMS["arm3a_stride_only"].resolve_worker_runtime_binding()
    assert b3a["worker_cli_runnable"] is False
    assert b3a["unwired_or_always_on_factors"] == {
        "stride_evidence_conditioned": "always_on_in_core:evidence_conditioned_v1"
    }

    b2a = CANONICAL_ABLATION_ARMS["arm2a_session_retrieval_only"].resolve_worker_runtime_binding()
    assert b2a["worker_cli_runnable"] is False
    assert b2a["unwired_or_always_on_factors"] == {
        "session_retrieval_t_gated": "not_wired_on_turn_cli_path"
    }


def test_run_ckpt_ablation_blocks_unwired_arms_before_restore_and_passes_worker_env(tmp_path: Path) -> None:
    from benchmark.runtime.codex import (
        LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV,
        LOOPX_BENCHMARK_SEMANTIC_UNIT_FOLD_ENV,
    )

    fx = _build_fixture_run(tmp_path / "src")
    ckpt_dir = tmp_path / "ckpt"
    sealed = pack_bench_ckpt(
        destination=ckpt_dir,
        task_id="grid_turing_robot",
        stage="mid_plateau",
        workspace=fx["workspace"],
        external_state=fx["external_state"],
        rollout_path=fx["rollout"],
        turn_id="turn-003",
        seq=3,
        loopx_state=fx["loopx_state"],
        scorer_argv=fx["scorer_argv"],
        dead_end_fingerprints=fx["dead_ends"],
    )

    observed_envs: dict[str, dict[str, str]] = {}

    def _custom_driver(slot: dict, clone_info: dict, verified: dict) -> dict:
        observed_envs[slot["arm_id"]] = dict(slot["worker_env"])
        base = float(clone_info["restored_score"])
        score = base + (4.0 if slot["arm_id"] == "arm1_auto_fold" else 1.0)
        return {
            "status": "completed",
            "stop_reason": "completed_budget",
            "effective_turns": 8,
            "attempted_fingerprints": [f"fp-{slot['slot_index']}"],
            "final_score": score,
            "peak_score": score,
            "active_compute_seconds": 28800.0,
            "control_plane_seconds": 50.0,
            "total_wall_seconds": 28900.0,
            "total_tool_calls": 200,
            "control_plane_tool_calls": 2,
            "total_context_tokens": 500_000,
            "control_plane_context_tokens": 5_000,
            "mechanism_activation": {
                "activated": None if slot["arm_id"] == "arm0_baseline" else True,
                "triggered_count": 0 if slot["arm_id"] == "arm0_baseline" else 2,
            },
            "billing_usd": "unknown",
        }

    # Always-on stride or unwired session_retrieval must fail closed before creating output_dir.
    for bad_arm in ("arm3a_stride_only", "arm2a_session_retrieval_only"):
        blocked_out = tmp_path / f"blocked-{bad_arm}"
        with pytest.raises(ValueError, match="unwired_or_always_on_ablation_arm"):
            run_ckpt_ablation(
                checkpoint_root=ckpt_dir,
                expected_sha256=sealed["checkpoint_sha256"],
                output_dir=blocked_out,
                arm_ids=["arm0_baseline", bad_arm],
                env={"PATH": "/usr/bin:/bin"},
                arm_driver=_custom_driver,
                evidence_tier="long_horizon_real_subscription",
            )
        assert not blocked_out.exists()

    # Wired arm1_auto_fold succeeds and receives exact TS-validated worker_env on dispatch.
    ok_out = tmp_path / "ok-arm1"
    summary = run_ckpt_ablation(
        checkpoint_root=ckpt_dir,
        expected_sha256=sealed["checkpoint_sha256"],
        output_dir=ok_out,
        arm_ids=["arm0_baseline", "arm1_auto_fold"],
        env={"PATH": "/usr/bin:/bin"},
        arm_driver=_custom_driver,
        evidence_tier="long_horizon_real_subscription",
    )
    assert summary["all_pairs_formal_eligible"] is True
    assert observed_envs["arm0_baseline"] == {LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV: "off"}
    assert observed_envs["arm1_auto_fold"][LOOPX_BENCHMARK_CONTEXT_STRATEGY_MODE_ENV] == "off"
    assert json.loads(observed_envs["arm1_auto_fold"][LOOPX_BENCHMARK_SEMANTIC_UNIT_FOLD_ENV]) == {
        "enabled": True,
        "high_watermark_ratio": 0.75,
        "mode": "high_watermark",
    }


def test_score_polarity_and_paired_ineligible_cross_contract_guards(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from benchmark.runtime import ckpt_ablation

    # 1. score_polarity inside manifest.point_metadata.paired_eligibility (PR #12155 contract)
    #    must be honored by resolve_metric_direction and conflict-checked against explicit args.
    ckpt_with_polarity = {
        "task_id": "grid_turing_robot",
        "stage": "mid_plateau",
        "score": 2189.0,
        "manifest": {
            "point_metadata": {
                "paired_eligibility": {
                    "paired_eligible": True,
                    "paired_ineligible_reason": None,
                    "score_polarity": "lower_is_better",
                }
            }
        },
    }
    assert resolve_metric_direction(ckpt_with_polarity) == (False, "lower_is_better")
    with pytest.raises(ValueError, match="metric_direction_conflict"):
        resolve_metric_direction(ckpt_with_polarity, higher_is_better=True)
    with pytest.raises(ValueError, match="score_polarity must be"):
        resolve_metric_direction({"task_id": "grid_turing_robot", "score_polarity": "bogus"})

    # 2. Saturated / paired_eligible=False checkpoint must fail closed before mkdir/restore
    #    when launching a formal long_horizon_real_subscription ABBA run.
    fx = _build_fixture_run(tmp_path / "src")
    ckpt_dir = tmp_path / "ckpt"
    sealed = pack_bench_ckpt(
        destination=ckpt_dir,
        task_id="grid_turing_robot",
        stage="mid_plateau",
        workspace=fx["workspace"],
        external_state=fx["external_state"],
        rollout_path=fx["rollout"],
        turn_id="turn-003",
        seq=3,
        loopx_state=fx["loopx_state"],
        scorer_argv=fx["scorer_argv"],
        dead_end_fingerprints=fx["dead_ends"],
    )
    orig_verify = ckpt_ablation.verify_bench_ckpt

    def _saturated_verify(root: Path, *, expected_sha256: str | None = None) -> dict:
        info = orig_verify(root, expected_sha256=expected_sha256)
        info["paired_eligible"] = False
        info["paired_ineligible_reason"] = "score_already_saturated"
        return info

    monkeypatch.setattr(ckpt_ablation, "verify_bench_ckpt", _saturated_verify)
    blocked_out = tmp_path / "blocked-saturated"
    with pytest.raises(ValueError, match="checkpoint_paired_ineligible.*score_already_saturated"):
        run_ckpt_ablation(
            checkpoint_root=ckpt_dir,
            expected_sha256=sealed["checkpoint_sha256"],
            output_dir=blocked_out,
            arm_ids=["arm0_baseline", "arm1_auto_fold"],
            env={"PATH": "/usr/bin:/bin"},
            arm_driver=lambda slot, clone_info, verified: {},
            evidence_tier="long_horizon_real_subscription",
        )
    assert not blocked_out.exists()


def test_duplicate_or_missing_abba_slot_demotes_pair_to_diagnostic_with_anomalies() -> None:
    ckpt_sha = "c" * 64
    plan = build_abba_schedule(checkpoint_sha256=ckpt_sha, arm_ids=["arm0_baseline", "arm1_auto_fold"])
    ckpt_info = {"task_id": "vliw_kernel_optimization", "stage": "deep_high_context", "score": 1098.0}

    def _row(slot: dict) -> dict:
        return {
            "slot_index": slot["slot_index"],
            "pair_id": slot["pair_id"],
            "abba_position": slot["abba_position"],
            "arm_id": slot["arm_id"],
            "restore_mode": slot["restore_mode"],
            "driver_kind": "custom_external_driver",
            "driver_name": "real_subscription_driver",
            "effective_turns": 20,
            "attempted_fingerprints": ["fp-1"],
            "peak_score": 1090.0 if slot["arm_id"] == "arm1_auto_fold" else 1098.0,
            "final_score": 1090.0 if slot["arm_id"] == "arm1_auto_fold" else 1098.0,
            "total_wall_seconds": 30000.0,
            "execution_intervals": [
                {"kind": "control_plane", "start_s": 0.0, "end_s": 100.0},
                {"kind": "active_compute", "start_s": 100.0, "end_s": 28900.0},
            ],
            "mechanism_activation": {
                "activated": None if slot["arm_id"] == "arm0_baseline" else True,
                "triggered_count": 0 if slot["arm_id"] == "arm0_baseline" else 1,
                "fallback_reasons": [],
                "receipts": [] if slot["arm_id"] == "arm0_baseline" else ["sha256:r1"],
            },
            "billing_usd": "unknown",
        }

    # 1. Complete A1/B1/B2/A2 control -> formal_eligible=True, abba_slot_integrity_ok=True.
    complete_rows = [_row(s) for s in plan["slots"]]
    ok_summary = summarize_ablation_results(
        plan=plan,
        checkpoint_info=ckpt_info,
        slot_results=complete_rows,
        evidence_tier="long_horizon_real_subscription",
    )
    assert ok_summary["all_pairs_formal_eligible"] is True
    assert ok_summary["abba_pairs"][0]["abba_slot_integrity_ok"] is True
    assert ok_summary["abba_pairs"][0]["slot_integrity_anomalies"] == []
    assert ok_summary["abba_pairs"][0]["qualification"] == "formal_abba"

    # 2. Replacing A2 with a duplicate of A1 MUST demote to diagnostic_only and record anomalies.
    dup_a1_rows = [complete_rows[0], complete_rows[1], complete_rows[2], dict(complete_rows[0])]
    dup_summary = summarize_ablation_results(
        plan=plan,
        checkpoint_info=ckpt_info,
        slot_results=dup_a1_rows,
        evidence_tier="long_horizon_real_subscription",
    )
    pair_dup = dup_summary["abba_pairs"][0]
    assert dup_summary["all_pairs_formal_eligible"] is False
    assert pair_dup["formal_eligible"] is False
    assert pair_dup["abba_slot_integrity_ok"] is False
    assert pair_dup["qualification"] == "diagnostic_only"
    assert "missing_abba_positions:A2" in pair_dup["slot_integrity_anomalies"]
    assert "duplicate_abba_positions:A1" in pair_dup["slot_integrity_anomalies"]
    assert "duplicate_slot_index:1" in pair_dup["slot_integrity_anomalies"]
    assert "plan_slot_identity_mismatch" in pair_dup["slot_integrity_anomalies"]
    assert any(
        c["note"] == "incomplete_or_duplicate_abba_slots_diagnostic_only"
        and "missing_abba_positions:A2" in c["anomalies"]
        for c in dup_summary["counterexamples"]
    )

    # 3. Missing A2 (3 rows) or arm/slot mismatch against plan MUST also demote to diagnostic_only.
    missing_a2_summary = summarize_ablation_results(
        plan=plan,
        checkpoint_info=ckpt_info,
        slot_results=complete_rows[:3],
        evidence_tier="long_horizon_real_subscription",
    )
    assert missing_a2_summary["all_pairs_formal_eligible"] is False
    assert missing_a2_summary["abba_pairs"][0]["qualification"] == "diagnostic_only"
    assert "missing_abba_positions:A2" in missing_a2_summary["abba_pairs"][0]["slot_integrity_anomalies"]

    swapped_arm_rows = [dict(r) for r in complete_rows]
    swapped_arm_rows[3]["arm_id"] = "arm1_auto_fold"
    swapped_summary = summarize_ablation_results(
        plan=plan,
        checkpoint_info=ckpt_info,
        slot_results=swapped_arm_rows,
        evidence_tier="long_horizon_real_subscription",
    )
    assert swapped_summary["all_pairs_formal_eligible"] is False
    assert swapped_summary["abba_pairs"][0]["abba_slot_integrity_ok"] is False
    assert "plan_slot_identity_mismatch" in swapped_summary["abba_pairs"][0]["slot_integrity_anomalies"]


def test_fail_closed_overhead_rounding_anchor_bool_subscription_bounds_and_billing() -> None:
    from benchmark.runtime.ckpt_ablation import (
        _compute_overhead_dimension,
        _normalize_mechanism_activation,
        enforce_local_subscription_only,
    )

    # 1. enforce_local_subscription_only rejects non-bool values (e.g. 0 or "false").
    for bad_flag in (0, "false", None):
        with pytest.raises(ValueError, match="local_subscription_only must be a boolean"):
            enforce_local_subscription_only({}, local_subscription_only=bad_flag)  # type: ignore[arg-type]

    # 2. select_highest_headroom_subscription rejects non-finite max_age_seconds and invalid now.
    now = 1797910700.0
    snap = {
        "desktop_unchanged": True,
        "accounts": [
            {"slot": "a", "availability": "available", "plan_type": "pro", "primary_used": 10, "observed_at": now - 5.0}
        ],
    }
    for bad_age in (float("inf"), float("nan"), True, 0.0, -5.0):
        with pytest.raises(ValueError, match="max_age_seconds must be a finite positive number"):
            select_highest_headroom_subscription(snap, now=now, max_age_seconds=bad_age)  # type: ignore[arg-type]
    for bad_now in (True, float("nan"), float("inf")):
        with pytest.raises(ValueError, match="now must be a finite timestamp or None"):
            select_highest_headroom_subscription(snap, now=bad_now)  # type: ignore[arg-type]

    # 3. _compute_overhead_dimension compares unrounded raw_ratio < 0.05 and rejects negative/NaN.
    just_under = _compute_overhead_dimension(499999, 10_000_000)  # 0.0499999 rounds to 0.05
    assert just_under["ratio"] == pytest.approx(0.05)
    assert just_under["under_5pct"] is True
    just_over = _compute_overhead_dimension(500001, 10_000_000)  # 0.0500001
    assert just_over["under_5pct"] is False
    assert _compute_overhead_dimension(-1.0, 100.0)["under_5pct"] is None
    assert _compute_overhead_dimension(float("nan"), 100.0)["under_5pct"] is None

    # 4. _normalize_mechanism_activation MUST NOT coerce string "false" to True for revert_anchor_committed.
    norm = _normalize_mechanism_activation(
        {
            "auto_fold_observation": {
                "context_tokens": 400_000,
                "context_window": 475_000,
                "high_watermark_ratio": 0.75,
                "revert_anchor_committed": "false",
                "revert_anchor_trust_level": "tool",
                "receipt_sha256": "sha256:abc",
            }
        }
    )
    assert norm["activated"] is False
    assert "missing_revert_anchor" in norm["fallback_reasons"]

    # 5. Bool/negative billing_usd stays "unknown" and zero wall_sec fails control_plane_under_5pct.
    plan = build_abba_schedule(checkpoint_sha256="b" * 64, arm_ids=["arm0_baseline", "arm1_auto_fold"])
    ckpt_info = {"task_id": "vliw_kernel_optimization", "stage": "mid", "score": 1098.0}
    rows = [
        {
            "slot_index": s["slot_index"],
            "pair_id": s["pair_id"],
            "arm_id": s["arm_id"],
            "abba_position": s["abba_position"],
            "restore_mode": s["restore_mode"],
            "driver_kind": "deterministic_smoke",
            "driver_name": "deterministic_smoke_arm_driver",
            "effective_turns": 1,
            "attempted_fingerprints": ["fp-1"],
            "peak_score": 1098.0,
            "final_score": 1098.0,
            "total_wall_seconds": 0.0,
            "control_plane_seconds": 0.0,
            "billing_usd": True if s["arm_id"] == "arm0_baseline" else -5.0,
        }
        for s in plan["slots"]
    ]
    summary = summarize_ablation_results(
        plan=plan,
        checkpoint_info=ckpt_info,
        slot_results=rows,
        evidence_tier="deterministic_smoke",
    )
    assert summary["arms"]["arm0_baseline"]["billing_usd"] == "unknown"
    assert summary["arms"]["arm1_auto_fold"]["billing_usd"] == "unknown"
    assert summary["arms"]["arm0_baseline"]["control_plane_under_5pct"] is False
    assert summary["all_arms_control_plane_under_5pct"] is False
