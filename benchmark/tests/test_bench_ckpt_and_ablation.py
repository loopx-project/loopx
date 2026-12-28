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
    deterministic_smoke_arm_driver,
    enforce_local_subscription_only,
    run_ckpt_ablation,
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


def _pack_fixture(destination: Path, fx: dict, *, task_id: str = "grid_turing_robot", **overrides) -> dict:
    inputs = {"workspace": fx["workspace"], "scorer_argv": fx["scorer_argv"], **overrides}
    return pack_bench_ckpt(
        destination=destination, task_id=task_id, stage="mid_plateau",
        external_state=fx["external_state"], rollout_path=fx["rollout"],
        turn_id="turn-003", seq=3, loopx_state=fx["loopx_state"], **inputs,
    )


def test_pack_verify_double_clean_restore_and_dual_mode_isolation(tmp_path: Path) -> None:
    fx = _build_fixture_run(tmp_path / "src")
    ckpt_dir = (tmp_path / "ckpt-mid-plateau").resolve()

    packed = _pack_fixture(
        ckpt_dir, fx,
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


@pytest.mark.parametrize("mutation", [
    "Path(__file__).write_text('# replaced')",
    "(ws / 'solver.py').write_text('# changed')",
    "print(json.dumps({'score': score, 'passed': False}))",
])
def test_matching_score_cannot_hide_changed_restore(tmp_path: Path, mutation: str) -> None:
    fx = _build_fixture_run(tmp_path / "src")
    with (fx["external_state"] / "score.py").open("a") as stream:
        stream.write(f"if 'restore-b-attached' in str(ws): {mutation}\n")
    root = (tmp_path / "point").resolve()
    packed = _pack_fixture(root, fx, task_id="test")
    out = (tmp_path / "qualify").resolve()
    with pytest.raises((ValueError, RuntimeError), match="artifact members differ|clean_restore_score_mismatch"):
        qualify_local_bundle(root, packed["checkpoint_sha256"], out)
    assert (out / "restore-a-managed" / "clone-binding.json").exists()
    assert not (out / "restore-b-attached" / "clone-binding.json").exists()


def test_summary_only_archives_and_tampering_are_rejected(tmp_path: Path) -> None:
    fx = _build_fixture_run(tmp_path / "src")

    # 1. Summary-only workspace (only evidence.json / summary.json) must be rejected.
    summary_ws = (tmp_path / "summary-only-ws").resolve()
    summary_ws.mkdir()
    (summary_ws / "evidence.json").write_text('{"files": 4}\n', encoding="utf-8")
    (summary_ws / "summary.json").write_text('{"score": 50.0}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="summary_only_archive_rejected"):
        _pack_fixture((tmp_path / "bad-ckpt-1").resolve(), fx, workspace=summary_ws)

    # 2. Rollout missing exact (turn_id, seq) boundary must be rejected.
    bad_rollout = (tmp_path / "summary-rollout.jsonl").resolve()
    bad_rollout.write_text('{"summary": "no real rollout events"}\n', encoding="utf-8")
    with pytest.raises(ValueError, match="summary_only_archive_rejected"):
        extract_visible_history_prefix(bad_rollout, turn_id="turn-003", seq=3)

    # 3. Byte tamper after sealing fails TS runtime.checkpoint_artifacts verification.
    ckpt_dir = (tmp_path / "tamper-ckpt").resolve()
    packed = _pack_fixture(ckpt_dir, fx)
    (ckpt_dir / "components" / "workspace" / "solver.py").write_text("# tampered\n", encoding="utf-8")
    with pytest.raises(Exception):
        verify_bench_ckpt(ckpt_dir, expected_sha256=packed["checkpoint_sha256"])


def test_lock_contention_and_historical_effect_replay_guards(tmp_path: Path) -> None:
    fx = _build_fixture_run(tmp_path / "src")
    ckpt_dir = (tmp_path / "ckpt").resolve()
    packed = _pack_fixture(ckpt_dir, fx, task_id="vliw_kernel_optimization")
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
    packed = _pack_fixture(ckpt_dir, fx, dead_end_fingerprints=fx["dead_ends"])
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
    assert not summary["all_arms_three_dim_control_plane_verified"]
    for arm in summary["arms"].values():
        assert arm["three_dim_overhead_status"] == "partial_wrapper_only"
        assert arm["tool_call_efficiency"]["total_tool_steps"] is None
        assert arm["context_occupancy_efficiency"]["cumulative_token_steps"] is None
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
    packed_split = _pack_fixture(
        ckpt_split, fx,
        scorer_argv=[sys.executable, str(scorer_path), "--config", str(cfg_file), "--state", str(state_file)],
    )
    ckpt_joined = (tmp_path / "ckpt-joined-args").resolve()
    packed_joined = _pack_fixture(
        ckpt_joined, fx,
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
            _pack_fixture(bad_dst, fx, scorer_argv=bad_argv)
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
    packed = _pack_fixture(ckpt_dir, fx, dead_end_fingerprints=fx["dead_ends"])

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
        assert slot["slot_budget_policy"]["active_compute_seconds"] == 7200
        assert slot["score_direction"] == "higher_is_better"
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
    for task_id in (
        "ad_placement_optimization",
        "grid_turing_robot",
        "vliw_kernel_optimization",
        "ffmpeg_deterministic_opt",
    ):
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

    cmd = [
        sys.executable, "-m", "benchmark.runtime.ckpt_ablation", "smoke", "--reverse-order",
        "--root", str(ckpt_dir), "--expected-sha256", packed["checkpoint_sha256"],
        "--output", str(tmp_path / "baab"), "--arm", "arm0_baseline", "--arm", "arm3a_stride_only",
    ]
    first = json.loads(subprocess.check_output(cmd))
    resumed = json.loads(subprocess.check_output([*cmd, "--resume"]))
    assert first["schedule_complete"] and resumed["resumed_slot_count"] == 4
    assert resumed["abba_pairs"] == first["abba_pairs"]

    alias = tmp_path / "output-link"
    alias.symlink_to(tmp_path / "baab", target_is_directory=True)
    output_index = cmd.index("--output") + 1
    aliased = [*cmd[:output_index], str(alias), *cmd[output_index + 1:], "--resume"]
    refused = subprocess.run(aliased, capture_output=True, text=True)
    assert refused.returncode != 0 and "output directory symlink" in refused.stderr
    assert json.loads((alias / "ablation-summary.json").read_bytes()) == resumed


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
        return _pack_fixture(checkpoint, fx, dead_end_fingerprints=fx["dead_ends"])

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


def test_ckpt_ablation_lossless_resume_min_active_hours_and_plan_guard(tmp_path: Path) -> None:
    fx = _build_fixture_run(tmp_path / "resume-src")
    ckpt_dir = (tmp_path / "resume-ckpt").resolve()
    packed = _pack_fixture(
        ckpt_dir, fx,
        task_id="ad_placement_optimization",
        dead_end_fingerprints=fx["dead_ends"],
    )
    out_dir = tmp_path / "ablation-resume-out"
    arms = ("arm0_baseline", "arm1_auto_fold")
    invoked: list[tuple[int, str]] = []

    def flaky_driver(slot: dict[str, object], clone_info: dict[str, object], ckpt: dict[str, object]) -> dict[str, object]:
        invoked.append((slot["slot_index"], slot["abba_position"]))
        assert slot["slot_budget_policy"]["active_compute_seconds"] == 28800
        if slot["slot_index"] == 3 and len(invoked) == 3:
            raise RuntimeError("simulated interruption at slot 3")
        base = float(ckpt["score"])
        gain = 2.0 if slot["arm_id"] != "arm0_baseline" else 0.5
        return {
            "peak_score": base + gain,
            "final_score": base + gain,
            "effective_turns": 10,
            "control_plane_seconds": 10.0,
            "total_wall_seconds": 31000.0,
            "active_compute_seconds": 28980.0,
            "active_compute_hours": 8.05,
            "peak_context_tokens": 12000,
            "cold_prefill_tokens": 2000,
            "cached_input_tokens": 9000,
            "uncached_input_tokens": 1000,
            "output_tokens": 500,
            "attempted_fingerprints": ["ok-1"],
            "billing_usd": "unknown",
            "stop_reason": "active_target_met",
            "anomalies": [],
        }

    args = dict(
        checkpoint_root=ckpt_dir, expected_sha256=packed["checkpoint_sha256"],
        output_dir=out_dir, arm_ids=arms, arm_driver=flaky_driver,
        evidence_tier="long_horizon_real_subscription", min_active_hours_per_slot=8.0, env={},
    )
    with pytest.raises(RuntimeError, match="simulated interruption"):
        run_ckpt_ablation(**args)
    assert invoked == [(1, "A1"), (2, "B1"), (3, "B2")]
    invoked.clear()
    args["resume"] = True
    with pytest.raises(ValueError, match="does not match"):
        run_ckpt_ablation(**{**args, "arm_ids": ("arm0_baseline", "arm3a_stride_only")})
    partial = out_dir / "slot-03-arm1_auto_fold-B2"
    marker = partial / "preserve.txt"
    marker.write_text("existing work")
    with pytest.raises(ValueError, match="incomplete clone"):
        run_ckpt_ablation(**args)
    assert not invoked and marker.read_text() == "existing work"

    # Simulate a stopped worker whose interrupted clone was independently archived.
    partial.rename(tmp_path / "archived-interrupted-clone")
    slot2 = out_dir / "slot-02-arm1_auto_fold-B1"
    saved = slot2 / "slot-summary.json"
    original = saved.read_bytes()
    for edits in (
        {"active_compute_seconds": 28799.9999, "active_compute_hours": 8.0},
        {"active_compute_seconds": None}, {"active_target_met": False},
        {"peak_score": True}, {"final_score": None},
        {"active_compute_verified": False}, {"retry_splitting_verified": False},
        {"active_budget_met": False}, {"total_wall_seconds": 1000}, {"driver_name": "unrelated"},
        {"restored_score_verified": 1}, {"evidence_tier": "deterministic_smoke"},
        {"plan_sha256": "0" * 64},
    ):
        modified = json.dumps({**json.loads(original), **edits})
        saved.write_text(modified)
        with pytest.raises(ValueError, match="Cannot (resume|reuse)"):
            run_ckpt_ablation(**args)
        assert not invoked and saved.read_text() == modified
    saved.write_bytes(original)
    binding = slot2 / "clone-binding.json"
    payload = binding.read_bytes()
    for change in (
        {"clone_id": "other"}, {"clone_session_id": "other"}, {"visible_history_sha256": "0" * 64},
        {"source_seq": float(json.loads(payload)["source_seq"])}, {"isolated_runtime_dir": "workspace"},
    ):
        binding.write_text(json.dumps({**json.loads(payload), **change}))
        with pytest.raises(ValueError, match="different restored clone"):
            run_ckpt_ablation(**args)
        assert not invoked
    binding.write_bytes(payload)
    barrier = slot2 / "historical-effect-barrier.json"
    original_barrier = barrier.read_bytes()
    barrier.write_text(json.dumps({**json.loads(original_barrier), "settled_effect_ids": []}))
    with pytest.raises(ValueError, match="different restored clone"):
        run_ckpt_ablation(**args)
    barrier.write_bytes(original_barrier)
    workspace = slot2 / "workspace"
    parked = workspace.rename(tmp_path / "parked")
    workspace.symlink_to(parked, target_is_directory=True)
    with pytest.raises(ValueError, match="isolated workspace"):
        run_ckpt_ablation(**args)
    workspace.unlink()
    parked.rename(workspace)
    assert not invoked
    with clone_exclusive_lock(slot2), pytest.raises(RuntimeError, match="contention"):
        run_ckpt_ablation(**args)
    with clone_exclusive_lock(out_dir), pytest.raises(RuntimeError, match="contention"):
        run_ckpt_ablation(**args)
    with pytest.raises(ValueError, match="does not match"):
        run_ckpt_ablation(**args, score_direction="lower_is_better")
    with pytest.raises(ValueError, match="does not match"):
        run_ckpt_ablation(**args, reverse_order=True)
    assert not invoked

    summary = run_ckpt_ablation(**args)
    assert invoked == [(3, "B2"), (4, "A2")]
    assert summary["resume_used"] is True
    assert summary["resumed_slot_count"] == 2
    assert summary["min_active_hours_per_slot"] == 8.0
    assert summary["all_slots_active_target_met"] is True
    assert summary["schedule_complete"] and len(summary["abba_pairs"]) == 1
    invoked.clear()
    assert run_ckpt_ablation(**args)["resumed_slot_count"] == 4
    assert not invoked

    # Validate even the last cached slot before refilling an earlier gap.
    slot2.rename(tmp_path / "archived-b1")
    (out_dir / "slot-04-arm0_baseline-A2" / "slot-summary.json").unlink()
    with pytest.raises(ValueError, match="incomplete clone"):
        run_ckpt_ablation(**args)
    assert not invoked and not slot2.exists()


def test_quarantine_shared_tmp_paths_fail_closed_and_concurrent_quarantine(tmp_path: Path) -> None:
    from benchmark.runtime.ckpt_ablation import quarantine_shared_tmp_paths

    watched_dir = tmp_path / "sentinel-dir"
    watched_file = tmp_path / "sentinel.py"
    watched_dir.mkdir()
    (watched_dir / "stray.py").write_text("x = 1\n", encoding="utf-8")
    watched_file.write_text("y = 2\n", encoding="utf-8")

    # Default (quarantine_dir=None) fails closed without moving anything.
    with pytest.raises(RuntimeError, match="Contamination sentinel failed"):
        quarantine_shared_tmp_paths([watched_dir, watched_file])
    assert watched_dir.exists() and watched_file.exists()

    # With quarantine_dir, relocates atomically and writes public-safe JSONL (zero local absolute paths).
    qdir = tmp_path / "quarantine"
    audit = tmp_path / "tmp-quarantine.jsonl"
    res = quarantine_shared_tmp_paths(
        [watched_dir, watched_file],
        quarantine_dir=qdir,
        audit_log_path=audit,
        slot_id="slot-01-B1",
    )
    assert res["clean"] is True
    assert res["quarantined_count"] == 2
    assert not watched_dir.exists() and not watched_file.exists()
    lines = [json.loads(line) for line in audit.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) == 2
    assert {r["entry_name"] for r in lines} == {"sentinel-dir", "sentinel.py"}
    for line in audit.read_text(encoding="utf-8").splitlines():
        assert str(tmp_path) not in line
    # Subsequent check is clean no-op.
    clean = quarantine_shared_tmp_paths([watched_dir, watched_file], quarantine_dir=qdir, audit_log_path=audit)
    assert clean == {"clean": True, "quarantined_count": 0, "quarantined_entries": []}


@pytest.mark.parametrize("other_arm", ["arm1_auto_fold", "arm3a_stride_only"])
def test_resume_binds_baseline_to_its_own_run(tmp_path: Path, other_arm: str) -> None:
    checkpoint = (tmp_path / "bundle").resolve()
    packed = _pack_fixture(checkpoint, _build_fixture_run(tmp_path / "src"))
    args = dict(checkpoint_root=checkpoint, expected_sha256=packed["checkpoint_sha256"], env={})
    stride = dict(args, arm_ids=["arm3a_stride_only"], output_dir=tmp_path / "stride")
    other = dict(args, arm_ids=[other_arm], output_dir=tmp_path / "other")
    original_plan = run_ckpt_ablation(**stride)["plan_sha256"]
    other_plan = run_ckpt_ablation(**other)["plan_sha256"]
    assert (original_plan == other_plan) is (other_arm == "arm3a_stride_only")
    name = "slot-01-arm0_baseline-A1"
    first = tmp_path / "stride" / name
    second = tmp_path / "other" / name
    binding = first / "clone-binding.json"
    assert json.loads(binding.read_bytes())["clone_session_id"] != json.loads(
        (second / binding.name).read_bytes()
    )["clone_session_id"]
    alias = tmp_path / "alias"
    alias.symlink_to(first.parent, target_is_directory=True)
    with pytest.raises(ValueError, match="output directory symlink"):
        run_ckpt_ablation(**{**stride, "output_dir": alias}, resume=True)
    for receipt in (binding, first / "historical-effect-barrier.json"):
        original = receipt.read_bytes()
        swapped = (second / receipt.name).read_bytes()
        receipt.write_bytes(swapped)
        with pytest.raises(ValueError, match="different restored clone"):
            run_ckpt_ablation(**stride, resume=True)
        assert receipt.read_bytes() == swapped
        receipt.write_bytes(original)
    assert run_ckpt_ablation(**stride, resume=True)["resumed_slot_count"] == 4


def test_driver_cannot_settle_after_losing_replay_barrier(tmp_path: Path) -> None:
    checkpoint = (tmp_path / "bundle").resolve()
    packed = _pack_fixture(checkpoint, _build_fixture_run(tmp_path / "src"))
    out = tmp_path / "schedule"

    def lose_barrier(slot, clone, verified):
        result = deterministic_smoke_arm_driver(slot, clone, verified)
        (Path(clone["destination"]) / "historical-effect-barrier.json").unlink()
        return result

    with pytest.raises(ValueError, match="historical-effect-barrier"):
        run_ckpt_ablation(
            checkpoint_root=checkpoint, expected_sha256=packed["checkpoint_sha256"],
            output_dir=out, arm_ids=["arm3a_stride_only"], arm_driver=lose_barrier, env={},
        )
    assert len(list(out.glob("slot-*"))) == 1
    assert not list(out.glob("slot-*/slot-summary.json"))
    assert not (out / "ablation-summary.json").exists()
