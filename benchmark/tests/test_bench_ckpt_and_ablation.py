"""Unit, negative-case, and deterministic smoke tests for bench_ckpt and ckpt_ablation."""
from __future__ import annotations

import json
from pathlib import Path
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
    enforce_local_subscription_only,
    run_ckpt_ablation,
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
    assert policy.evaluate_fault(idle_seconds=120, consecutive_scorer_crashes=0, consecutive_stale_blocker_turns=2) is None
    assert policy.evaluate_fault(idle_seconds=1800) == "fault_process_hang"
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
    assert (ablation_out / "ablation-summary.md").is_file()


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
