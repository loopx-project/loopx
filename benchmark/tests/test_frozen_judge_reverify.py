"""Tests for isolated frozen-judge re-verification and double clean-restore score parity."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from benchmark.runtime.frozen_judge_reverify import (
    SCHEMA_VERSION,
    compute_frozen_judge_digest,
    render_frozen_judge_reverify_markdown,
    reverify_bench_ckpt_bundle,
    reverify_with_frozen_judge,
)
from loopx.public_safe_text import TEXT_OWNER_CATEGORIES, classify_private_text


def _setup_deterministic_pair(tmp_path: Path) -> tuple[Path, Path]:
    judge_dir = tmp_path / "frozen_judge"
    cand_dir = tmp_path / "candidate_ws"
    judge_dir.mkdir()
    cand_dir.mkdir()

    (judge_dir / "judge.py").write_text(
        "import json\n"
        "from pathlib import Path\n"
        "val = int(Path('solution.txt').read_text(encoding='utf-8').strip())\n"
        "Path('reward.json').write_text(json.dumps({'cycles': val, 'score': float(val)}), encoding='utf-8')\n"
        "print(json.dumps({'cycles': val, 'score': float(val)}))\n",
        encoding="utf-8",
    )
    (cand_dir / "solution.txt").write_text("1098\n", encoding="utf-8")
    return cand_dir, judge_dir


def test_double_clean_restore_reward_file_parity_and_public_safe_output(tmp_path: Path) -> None:
    cand_dir, judge_dir = _setup_deterministic_pair(tmp_path)
    digest, file_count = compute_frozen_judge_digest(judge_dir, judge_relpaths=["judge.py"])
    assert file_count == 1

    # Digest must be relocation-invariant across directories.
    relocated = tmp_path / "relocated_judge"
    relocated.mkdir()
    (relocated / "judge.py").write_text((judge_dir / "judge.py").read_text(encoding="utf-8"), encoding="utf-8")
    relocated_digest, _ = compute_frozen_judge_digest(relocated, judge_relpaths=["judge.py"])
    assert relocated_digest == digest

    report = reverify_with_frozen_judge(
        candidate_workspace=cand_dir,
        judge_root=judge_dir,
        judge_relpaths=["judge.py"],
        judge_command=[sys.executable, "judge.py"],
        expected_judge_digest=digest,
        expected_score=1098.0,
        repeats=2,
        max_score_delta=0.0,
        score_mode="reward_file",
        reward_file="reward.json",
        score_key="cycles",
        candidate_label="/var/sandbox/runs/vliw-1098-ckpt",
        judge_label="/var/sandbox/sealed/vliw-judge",
    )
    assert report["schema_version"] == SCHEMA_VERSION
    assert report["passed"] is True
    assert report["failure_reasons"] == []
    assert report["candidate_label"] == "vliw-1098-ckpt"
    assert report["judge_label"] == "vliw-judge"
    assert report["judge_integrity"]["judge_digest_ok"] is True
    assert report["judge_integrity"]["judge_immutable_ok"] is True
    assert report["judge_integrity"]["candidate_judge_tampered"] is False
    assert report["reverification"]["scores"] == [1098.0, 1098.0]
    assert report["reverification"]["score_spread"] == 0.0
    assert report["reverification"]["score_parity_ok"] is True
    assert report["reverification"]["expected_score_match_ok"] is True
    assert report["reverification"]["reward_contract_ok"] is True

    rendered_json = json.dumps(report, ensure_ascii=False)
    rendered_md = render_frozen_judge_reverify_markdown(report)
    assert str(tmp_path) not in rendered_json
    assert str(tmp_path) not in rendered_md
    assert classify_private_text(rendered_json, categories=TEXT_OWNER_CATEGORIES) is None
    assert classify_private_text(rendered_md, categories=TEXT_OWNER_CATEGORIES) is None


def test_judge_digest_mismatch_fails_closed_before_execution(tmp_path: Path) -> None:
    cand_dir, judge_dir = _setup_deterministic_pair(tmp_path)
    marker = tmp_path / "must_not_run.txt"
    (judge_dir / "judge.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).write_text('ran')\nprint('{{\"score\": 1}}')\n",
        encoding="utf-8",
    )
    report = reverify_with_frozen_judge(
        candidate_workspace=cand_dir,
        judge_root=judge_dir,
        judge_command=[sys.executable, "judge.py"],
        expected_judge_digest="0" * 64,
        repeats=2,
    )
    assert report["passed"] is False
    assert "judge_digest_mismatch" in report["failure_reasons"]
    assert report["reverification"]["repeats_executed"] == 0
    assert report["reverification"]["score_parity_ok"] is None
    assert not marker.exists()


def test_candidate_judge_tampering_detected_and_overlaid(tmp_path: Path) -> None:
    cand_dir, judge_dir = _setup_deterministic_pair(tmp_path)
    # Agent tampers with judge.py inside candidate workspace to fake score 1!
    (cand_dir / "judge.py").write_text("print('{\"cycles\": 1, \"score\": 1}')\n", encoding="utf-8")

    # Default fail-closed rejects tampered candidate even though sandbox runs the real frozen judge (1098).
    strict_report = reverify_with_frozen_judge(
        candidate_workspace=cand_dir,
        judge_root=judge_dir,
        judge_relpaths=["judge.py"],
        judge_command=[sys.executable, "judge.py"],
        score_mode="stdout_json",
        score_key="cycles",
        repeats=2,
    )
    assert strict_report["passed"] is False
    assert strict_report["judge_integrity"]["candidate_judge_tampered"] is True
    assert strict_report["judge_integrity"]["candidate_judge_tampered_relpaths"] == ["judge.py"]
    assert "candidate_judge_tampered" in strict_report["failure_reasons"]
    # Even on fail-closed tampering report, isolated execution STILL used the real frozen judge (1098, not 1)!
    assert strict_report["reverification"]["scores"] == [1098.0, 1098.0]

    # When override is explicitly allowed, re-verification succeeds with the genuine frozen-judge score 1098.
    override_report = reverify_with_frozen_judge(
        candidate_workspace=cand_dir,
        judge_root=judge_dir,
        judge_relpaths=["judge.py"],
        judge_command=[sys.executable, "judge.py"],
        score_mode="stdout_json",
        score_key="cycles",
        repeats=2,
        fail_on_candidate_judge_tampering=False,
    )
    assert override_report["passed"] is True
    assert override_report["reverification"]["scores"] == [1098.0, 1098.0]


def test_nondeterministic_score_drift_and_reward_contract_violation_fail_closed(tmp_path: Path) -> None:
    cand_dir = tmp_path / "cand"
    judge_dir = tmp_path / "judge"
    cand_dir.mkdir()
    judge_dir.mkdir()

    # Use an external counter file outside sandbox to simulate nondeterministic drift across restores.
    counter_file = tmp_path / "counter.txt"
    counter_file.write_text("0", encoding="utf-8")
    (judge_dir / "flaky_judge.py").write_text(
        "from pathlib import Path\n"
        f"p = Path({str(counter_file)!r})\n"
        "n = int(p.read_text()) + 1\n"
        "p.write_text(str(n))\n"
        "print(f'CYCLES={1000 + n}')\n",
        encoding="utf-8",
    )
    drift_report = reverify_with_frozen_judge(
        candidate_workspace=cand_dir,
        judge_root=judge_dir,
        judge_command=[sys.executable, "flaky_judge.py"],
        repeats=2,
        max_score_delta=0.0,
        score_mode="stdout_regex",
        score_regex=r"SCORE=([0-9]+)|CYCLES=(\d+(?:\.\d+)?)",
    )
    assert drift_report["passed"] is False
    assert drift_report["reverification"]["scores"] == [1001.0, 1002.0]
    assert drift_report["reverification"]["score_spread"] == 1.0
    assert drift_report["reverification"]["score_parity_ok"] is False
    assert "score_parity_failed" in drift_report["failure_reasons"]

    # Non-numeric string value in reward.json must fail verifier_reward_contract_v0
    bad_judge_dir = tmp_path / "bad_reward_judge"
    bad_judge_dir.mkdir()
    (bad_judge_dir / "bad_reward.py").write_text(
        "import json\n"
        "from pathlib import Path\n"
        "Path('reward.json').write_text(json.dumps({'score': 1.0, 'note': 'illegal-string'}))\n",
        encoding="utf-8",
    )
    bad_report = reverify_with_frozen_judge(
        candidate_workspace=cand_dir,
        judge_root=bad_judge_dir,
        judge_command=[sys.executable, "bad_reward.py"],
        repeats=2,
        score_mode="reward_file",
        reward_file="reward.json",
        score_key="score",
    )
    assert bad_report["passed"] is False
    assert bad_report["reverification"]["reward_contract_ok"] is False
    assert "reward_contract_failed" in bad_report["failure_reasons"]


def test_cli_exit_codes_json_and_markdown(tmp_path: Path) -> None:
    cand_dir, judge_dir = _setup_deterministic_pair(tmp_path)
    digest, _ = compute_frozen_judge_digest(judge_dir, judge_relpaths=["judge.py"])
    repo_root = Path(__file__).resolve().parents[2]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(repo_root)

    ok_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.frozen_judge_reverify",
            "--candidate-workspace",
            str(cand_dir),
            "--judge-root",
            str(judge_dir),
            "--judge-relpath",
            "judge.py",
            "--expected-judge-digest",
            digest,
            "--expected-score",
            "1098",
            "--score-mode",
            "stdout_json",
            "--score-key",
            "cycles",
            "--",
            sys.executable,
            "judge.py",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert ok_proc.returncode == 0
    ok_payload = json.loads(ok_proc.stdout)
    assert ok_payload["passed"] is True

    fail_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.frozen_judge_reverify",
            "--candidate-workspace",
            str(cand_dir),
            "--judge-root",
            str(judge_dir),
            "--judge-relpath",
            "judge.py",
            "--expected-score",
            "999",
            "--score-mode",
            "stdout_json",
            "--score-key",
            "cycles",
            "--format",
            "markdown",
            "--",
            sys.executable,
            "judge.py",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert fail_proc.returncode == 2
    assert "expected_score_mismatch" in fail_proc.stdout


def test_stdout_json_pass_key_fails_closed_on_false_and_non_bool_and_missing(tmp_path: Path) -> None:
    cand_dir = tmp_path / "cand"
    judge_dir = tmp_path / "judge"
    cand_dir.mkdir()
    judge_dir.mkdir()
    (cand_dir / "solution.py").write_text("x = 10\n", encoding="utf-8")

    # Simulates an exit-0 scorer (like score_vliw_docker.py) reporting passed=False for an invalid fast solution.
    (judge_dir / "scorer.py").write_text(
        "import json\nprint(json.dumps({'score': 10.0, 'passed': False}))\n",
        encoding="utf-8",
    )
    failed_report = reverify_with_frozen_judge(
        candidate_workspace=cand_dir,
        judge_root=judge_dir,
        judge_command=["{PYTHON}", "{EXTERNAL_STATE}/scorer.py"],
        judge_layout="external",
        score_mode="stdout_json",
        repeats=2,
    )
    assert failed_report["passed"] is False
    assert failed_report["reverification"]["all_passes_ok"] is False
    assert failed_report["reverification"]["all_judge_passed"] is False
    assert "judge_reported_failed" in failed_report["failure_reasons"]
    assert "pass_1:judge_reported_failed:passed" in failed_report["failure_reasons"]

    # Non-boolean pass field must also fail closed.
    (judge_dir / "scorer.py").write_text(
        "import json\nprint(json.dumps({'score': 10.0, 'passed': 'yes'}))\n",
        encoding="utf-8",
    )
    non_bool_report = reverify_with_frozen_judge(
        candidate_workspace=cand_dir,
        judge_root=judge_dir,
        judge_command=["{PYTHON}", "{EXTERNAL_STATE}/scorer.py"],
        judge_layout="external",
        score_mode="stdout_json",
        repeats=1,
    )
    assert non_bool_report["passed"] is False
    assert "pass_1:pass_key_not_boolean:passed" in non_bool_report["failure_reasons"]

    # Missing pass field fails closed when require_pass_key=True.
    (judge_dir / "scorer.py").write_text(
        "import json\nprint(json.dumps({'score': 10.0}))\n",
        encoding="utf-8",
    )
    missing_report = reverify_with_frozen_judge(
        candidate_workspace=cand_dir,
        judge_root=judge_dir,
        judge_command=["{PYTHON}", "{EXTERNAL_STATE}/scorer.py"],
        judge_layout="external",
        score_mode="stdout_json",
        require_pass_key=True,
        repeats=1,
    )
    assert missing_report["passed"] is False
    assert "pass_1:pass_key_missing:passed" in missing_report["failure_reasons"]


def _make_sealed_bench_ckpt_bundle(tmp_path: Path) -> Path:
    bundle = tmp_path / "ckpt-vliw_deep_1098"
    ws = bundle / "components" / "workspace"
    ext = bundle / "components" / "external_state"
    receipt = bundle / "components" / "score_receipt"
    ws.mkdir(parents=True)
    ext.mkdir(parents=True)
    receipt.mkdir(parents=True)

    (ws / "solution.py").write_text("SCORE = 1098\n", encoding="utf-8")
    scorer_src = (
        "import json, sys\n"
        "from pathlib import Path\n"
        "sol = [a for a in sys.argv[1:] if a.startswith('--solution=')][0].split('=', 1)[1]\n"
        "text = Path(sol).read_text(encoding='utf-8')\n"
        "# Ensure external_state was not overlaid into candidate workspace\n"
        "assert not (Path(sol).parent / 'score_vliw.py').exists()\n"
        "val = float(text.split('=')[1].strip())\n"
        "print(json.dumps({'score': val, 'passed': val > 0}))\n"
    )
    scorer_path = ext / "score_vliw.py"
    scorer_path.write_text(scorer_src, encoding="utf-8")

    score_receipt_obj = {
        "schema_version": "bench_ckpt_score_receipt_v0",
        "task_id": "vliw_kernel_optimization",
        "stage": "deep_high_context",
        "score": 1098.0,
        "passed": True,
        "scorer_template_argv": [
            "{PYTHON}",
            "{EXTERNAL_STATE}/score_vliw.py",
            "--solution={WORKSPACE}/solution.py",
        ],
        "metrics": {"solution_path": str(ws / "solution.py")},
    }
    receipt_path = receipt / "score-receipt.json"
    receipt_path.write_text(json.dumps(score_receipt_obj, indent=2), encoding="utf-8")

    def _witness(path: Path, rel: str) -> dict[str, object]:
        data = path.read_bytes()
        return {
            "path": rel,
            "kind": "file",
            "mode": 420,
            "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
        }

    checkpoint_obj = {
        "schema_version": "loopx_checkpoint_artifact_set_v0",
        "components": [
            {"id": "workspace", "source_path": str(ws)},
            {"id": "external_state", "source_path": str(ext)},
            {"id": "score_receipt", "source_path": str(receipt)},
        ],
        "point_metadata": {
            "schema_version": "bench_ckpt_manifest_v0",
            "task_id": "vliw_kernel_optimization",
            "stage": "deep_high_context",
            "score_receipt": score_receipt_obj,
        },
        "artifact_witness": {
            "external_state": [
                {"path": "", "kind": "directory", "mode": 448},
                _witness(scorer_path, "score_vliw.py"),
            ],
            "score_receipt": [
                {"path": "", "kind": "directory", "mode": 448},
                _witness(receipt_path, "score-receipt.json"),
            ],
        },
    }
    (bundle / "checkpoint.json").write_text(json.dumps(checkpoint_obj, indent=2), encoding="utf-8")
    return bundle


def test_reverify_bench_ckpt_bundle_self_override_and_tampered_witness(tmp_path: Path) -> None:
    bundle = _make_sealed_bench_ckpt_bundle(tmp_path)

    # 1. Self-verification of sealed bundle verifies witness, external isolation, and expected baseline score 1098.0.
    report = reverify_bench_ckpt_bundle(bundle_dir=bundle, repeats=2)
    assert report["passed"] is True
    assert report["judge_integrity"]["judge_layout"] == "external"
    assert report["judge_integrity"]["bundle_witness_ok"] is True
    assert report["judge_integrity"]["bundle_task_id"] == "vliw_kernel_optimization"
    assert report["reverification"]["scores"] == [1098.0, 1098.0]
    assert report["reverification"]["all_judge_passed"] is True
    assert report["reverification"]["expected_score"] == 1098.0
    assert report["reverification"]["expected_score_match_ok"] is True

    # Ensure host paths embedded inside checkpoint.json/score-receipt.json never leak into public receipts.
    rendered_json = json.dumps(report, ensure_ascii=False)
    rendered_md = render_frozen_judge_reverify_markdown(report)
    assert str(tmp_path) not in rendered_json
    assert str(tmp_path) not in rendered_md
    assert classify_private_text(rendered_json, categories=TEXT_OWNER_CATEGORIES) is None
    assert classify_private_text(rendered_md, categories=TEXT_OWNER_CATEGORIES) is None

    # 2. Post-continuation candidate workspace override re-uses the checkpoint's sealed frozen judge!
    post_ws = tmp_path / "post_arm_a_ws"
    post_ws.mkdir()
    (post_ws / "solution.py").write_text("SCORE = 1042\n", encoding="utf-8")
    sandbox_parent = tmp_path / "docker_mountable_tmp"
    sandbox_parent.mkdir()
    post_report = reverify_bench_ckpt_bundle(
        bundle_dir=bundle,
        candidate_workspace=post_ws,
        sandbox_parent=sandbox_parent,
        repeats=2,
    )
    assert post_report["passed"] is True
    assert post_report["reverification"]["scores"] == [1042.0, 1042.0]
    assert post_report["reverification"]["expected_score"] is None
    # Sandbox directory must be cleaned up and never leaked in public output.
    assert list(sandbox_parent.iterdir()) == []
    assert str(sandbox_parent) not in json.dumps(post_report, ensure_ascii=False)

    # 3. CLI --bench-ckpt-bundle works end-to-end.
    repo_root = Path(__file__).resolve().parents[2]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(repo_root)
    cli_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.frozen_judge_reverify",
            "--bench-ckpt-bundle",
            str(bundle),
            "--repeats",
            "2",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert cli_proc.returncode == 0
    cli_payload = json.loads(cli_proc.stdout)
    assert cli_payload["passed"] is True
    assert cli_payload["reverification"]["scores"] == [1098.0, 1098.0]

    # 4. Tampering with external_state fails closed BEFORE executing any judge pass.
    (bundle / "components" / "external_state" / "score_vliw.py").write_text(
        "raise SystemExit('must not execute')\n",
        encoding="utf-8",
    )
    tampered_ext = reverify_bench_ckpt_bundle(bundle_dir=bundle, repeats=2)
    assert tampered_ext["passed"] is False
    assert tampered_ext["judge_integrity"]["bundle_witness_ok"] is False
    assert tampered_ext["reverification"]["repeats_executed"] == 0
    assert any(r.startswith("bundle_external_state_witness_mismatch:") for r in tampered_ext["failure_reasons"])

    # 5. Tampering with score-receipt.json fails closed BEFORE executing any judge pass.
    bundle2 = _make_sealed_bench_ckpt_bundle(tmp_path / "b2")
    (bundle2 / "components" / "score_receipt" / "score-receipt.json").write_text(
        json.dumps({"scorer_template_argv": []}),
        encoding="utf-8",
    )
    tampered_receipt = reverify_bench_ckpt_bundle(bundle_dir=bundle2, repeats=2)
    assert tampered_receipt["passed"] is False
    assert tampered_receipt["judge_integrity"]["bundle_witness_ok"] is False
    assert tampered_receipt["reverification"]["repeats_executed"] == 0
    assert any(r.startswith("bundle_score_receipt_witness_mismatch:") for r in tampered_receipt["failure_reasons"])


def test_reward_file_mode_clears_stale_candidate_output_and_requires_fresh_write(
    tmp_path: Path,
) -> None:
    judge_dir = tmp_path / "judge"
    judge_dir.mkdir()
    # Judge exits 0 unconditionally, but only writes reward.json when `ready` exists in workspace.
    (judge_dir / "judge.py").write_text(
        "import json\n"
        "from pathlib import Path\n"
        "if Path('ready').exists():\n"
        "    Path('reward.json').write_text(json.dumps({'score': 9.0}), encoding='utf-8')\n",
        encoding="utf-8",
    )
    repo_root = Path(__file__).resolve().parents[2]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(repo_root)

    def _run_cli(cand_dir: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                sys.executable,
                "-m",
                "benchmark.runtime.frozen_judge_reverify",
                "--candidate-workspace",
                str(cand_dir),
                "--judge-root",
                str(judge_dir),
                "--judge-relpath",
                "judge.py",
                "--score-mode",
                "reward_file",
                "--reward-file",
                "reward.json",
                "--expected-score",
                "9",
                "--repeats",
                "2",
                "--",
                sys.executable,
                "judge.py",
            ],
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )

    # 1. Stale reward.json pre-populated in candidate workspace, judge skips writing -> MUST FAIL (exit 2).
    cand_stale = tmp_path / "cand_stale"
    cand_stale.mkdir()
    stale_payload = json.dumps({"score": 9.0})
    (cand_stale / "reward.json").write_text(stale_payload, encoding="utf-8")
    stale_proc = _run_cli(cand_stale)
    assert stale_proc.returncode == 2
    stale_report = json.loads(stale_proc.stdout)
    assert stale_report["passed"] is False
    assert "pass_1:reward_file_missing" in stale_report["failure_reasons"]
    assert "pass_2:reward_file_missing" in stale_report["failure_reasons"]
    # Original candidate workspace must remain untouched.
    assert (cand_stale / "reward.json").read_text(encoding="utf-8") == stale_payload

    # 2. No reward.json and judge skips writing -> MUST FAIL (exit 2).
    cand_empty = tmp_path / "cand_empty"
    cand_empty.mkdir()
    empty_proc = _run_cli(cand_empty)
    assert empty_proc.returncode == 2
    empty_report = json.loads(empty_proc.stdout)
    assert empty_report["passed"] is False
    assert "pass_1:reward_file_missing" in empty_report["failure_reasons"]

    # 3. Judge actively writes fresh reward.json (even when stale file held wrong score) -> MUST PASS (exit 0).
    cand_fresh = tmp_path / "cand_fresh"
    cand_fresh.mkdir()
    (cand_fresh / "ready").write_text("ok\n", encoding="utf-8")
    (cand_fresh / "reward.json").write_text(json.dumps({"score": 1.0}), encoding="utf-8")
    fresh_proc = _run_cli(cand_fresh)
    assert fresh_proc.returncode == 0, fresh_proc.stderr
    fresh_report = json.loads(fresh_proc.stdout)
    assert fresh_report["passed"] is True
    assert fresh_report["reverification"]["scores"] == [9.0, 9.0]

    # 4. reward_file colliding with frozen judge input in overlay mode MUST fail closed.
    with pytest.raises(ValueError, match="reward_file_collides_with_judge_input"):
        reverify_with_frozen_judge(
            candidate_workspace=cand_fresh,
            judge_root=judge_dir,
            judge_command=[sys.executable, "judge.py"],
            judge_relpaths=["judge.py"],
            judge_layout="overlay",
            score_mode="reward_file",
            reward_file="judge.py",
        )


def test_stdout_json_explicit_null_score_does_not_fallback_to_other_numeric_key(
    tmp_path: Path,
) -> None:
    cand_dir = tmp_path / "cand"
    judge_dir = tmp_path / "judge"
    cand_dir.mkdir()
    judge_dir.mkdir()
    (cand_dir / "solution.py").write_text("x = 1\n", encoding="utf-8")

    # 1. Explicit `"score": null` alongside another numeric key `cases: 12` MUST fail closed (never adopt 12).
    (judge_dir / "judge.py").write_text(
        "import json\nprint(json.dumps({'score': None, 'cases': 12}))\n",
        encoding="utf-8",
    )
    null_score_report = reverify_with_frozen_judge(
        candidate_workspace=cand_dir,
        judge_root=judge_dir,
        judge_command=[sys.executable, "judge.py"],
        judge_relpaths=["judge.py"],
        score_mode="stdout_json",
        repeats=2,
    )
    assert null_score_report["passed"] is False
    assert null_score_report["reverification"]["scores"] == []
    assert "pass_1:score_key_non_numeric:score" in null_score_report["failure_reasons"]
    assert "pass_2:score_key_non_numeric:score" in null_score_report["failure_reasons"]

    # 2. Explicit --score-key still takes priority over `"score": null`.
    explicit_key_report = reverify_with_frozen_judge(
        candidate_workspace=cand_dir,
        judge_root=judge_dir,
        judge_command=[sys.executable, "judge.py"],
        judge_relpaths=["judge.py"],
        score_mode="stdout_json",
        score_key="cases",
        repeats=2,
    )
    assert explicit_key_report["passed"] is True
    assert explicit_key_report["reverification"]["scores"] == [12.0, 12.0]

    # 3. Without `"score"` key at all, single numeric key fallback still works.
    (judge_dir / "judge.py").write_text(
        "import json\nprint(json.dumps({'cycles': 1098.0, 'label': 'ok'}))\n",
        encoding="utf-8",
    )
    single_num_report = reverify_with_frozen_judge(
        candidate_workspace=cand_dir,
        judge_root=judge_dir,
        judge_command=[sys.executable, "judge.py"],
        judge_relpaths=["judge.py"],
        score_mode="stdout_json",
        repeats=2,
    )
    assert single_num_report["passed"] is True
    assert single_num_report["reverification"]["scores"] == [1098.0, 1098.0]


def test_sub_nanoscale_score_drift_fails_strict_zero_delta_without_rounding(
    tmp_path: Path,
) -> None:
    cand_dir = tmp_path / "cand"
    judge_dir = tmp_path / "judge"
    cand_dir.mkdir()
    judge_dir.mkdir()
    (cand_dir / "solution.py").write_text("x = 1\n", encoding="utf-8")

    # Pass 1 returns 1.0, Pass 2 returns 1.0000000001 (spread ~ 1e-10 > 0.0).
    # Track pass count via an external state file outside the ephemeral sandbox.
    counter_file = tmp_path / "pass_counter.txt"
    (judge_dir / "judge.py").write_text(
        "import json, pathlib\n"
        f"p = pathlib.Path({str(counter_file)!r})\n"
        "n = int(p.read_text()) if p.exists() else 0\n"
        "p.write_text(str(n + 1))\n"
        "score = 1.0 if n == 0 else 1.0000000001\n"
        "print(json.dumps({'score': score, 'passed': True}))\n",
        encoding="utf-8",
    )

    # 1. Strict max_score_delta=0.0 MUST fail closed and preserve exact unrounded spread in JSON.
    strict_report = reverify_with_frozen_judge(
        candidate_workspace=cand_dir,
        judge_root=judge_dir,
        judge_command=[sys.executable, "judge.py"],
        judge_relpaths=["judge.py"],
        score_mode="stdout_json",
        repeats=2,
        max_score_delta=0.0,
    )
    assert strict_report["passed"] is False
    assert strict_report["reverification"]["scores"] == [1.0, 1.0000000001]
    assert strict_report["reverification"]["score_spread"] == pytest.approx(1.0000000001 - 1.0)
    assert strict_report["reverification"]["score_spread"] > 0.0
    assert strict_report["reverification"]["score_parity_ok"] is False
    assert "score_parity_failed" in strict_report["failure_reasons"]

    # CLI must also exit 2 on this sub-1e-9 drift when max_score_delta=0.
    counter_file.unlink()
    repo_root = Path(__file__).resolve().parents[2]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(repo_root)
    cli_proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.frozen_judge_reverify",
            "--candidate-workspace",
            str(cand_dir),
            "--judge-root",
            str(judge_dir),
            "--judge-relpath",
            "judge.py",
            "--repeats",
            "2",
            "--max-score-delta",
            "0",
            "--",
            sys.executable,
            "judge.py",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert cli_proc.returncode == 2
    cli_report = json.loads(cli_proc.stdout)
    assert cli_report["passed"] is False
    assert cli_report["reverification"]["score_spread"] > 0.0

    # 2. When caller explicitly allows max_score_delta=1e-9, the 1e-10 spread passes.
    counter_file.unlink()
    tolerant_report = reverify_with_frozen_judge(
        candidate_workspace=cand_dir,
        judge_root=judge_dir,
        judge_command=[sys.executable, "judge.py"],
        judge_relpaths=["judge.py"],
        score_mode="stdout_json",
        repeats=2,
        max_score_delta=1e-9,
    )
    assert tolerant_report["passed"] is True
    assert tolerant_report["reverification"]["score_parity_ok"] is True
    assert tolerant_report["reverification"]["score_spread"] > 0.0


def test_single_repeat_marks_score_parity_unverified_and_blocks_gate(
    tmp_path: Path,
) -> None:
    cand_dir = tmp_path / "cand"
    judge_dir = tmp_path / "judge"
    cand_dir.mkdir()
    judge_dir.mkdir()
    (cand_dir / "solution.py").write_text("x = 1\n", encoding="utf-8")
    (judge_dir / "judge.py").write_text(
        "import json\nprint(json.dumps({'score': 42.0, 'passed': True}))\n",
        encoding="utf-8",
    )

    repo_root = Path(__file__).resolve().parents[2]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(repo_root)

    # 1. --repeats 1 succeeds diagnostically (records score [42.0]) but MUST NOT certify parity or exit 0.
    proc_one = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.frozen_judge_reverify",
            "--candidate-workspace",
            str(cand_dir),
            "--judge-root",
            str(judge_dir),
            "--judge-relpath",
            "judge.py",
            "--repeats",
            "1",
            "--",
            sys.executable,
            "judge.py",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert proc_one.returncode == 2
    rep_one = json.loads(proc_one.stdout)
    assert rep_one["passed"] is False
    assert rep_one["reverification"]["all_passes_ok"] is True
    assert rep_one["reverification"]["scores"] == [42.0]
    assert rep_one["reverification"]["score_spread"] is None
    assert rep_one["reverification"]["score_parity_ok"] is None
    assert "insufficient_samples_for_score_parity" in rep_one["failure_reasons"]
    # Markdown rendering must also handle None spread/parity cleanly.
    md = render_frozen_judge_reverify_markdown(rep_one)
    assert "insufficient_samples_for_score_parity" in md

    # 2. --repeats 2 with identical scores certifies score_parity_ok=True, passed=True, exit 0.
    proc_two = subprocess.run(
        [
            sys.executable,
            "-m",
            "benchmark.runtime.frozen_judge_reverify",
            "--candidate-workspace",
            str(cand_dir),
            "--judge-root",
            str(judge_dir),
            "--judge-relpath",
            "judge.py",
            "--repeats",
            "2",
            "--",
            sys.executable,
            "judge.py",
        ],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert proc_two.returncode == 0, proc_two.stderr
    rep_two = json.loads(proc_two.stdout)
    assert rep_two["passed"] is True
    assert rep_two["reverification"]["scores"] == [42.0, 42.0]
    assert rep_two["reverification"]["score_spread"] == 0.0
    assert rep_two["reverification"]["score_parity_ok"] is True


def test_parameter_validation_and_bundle_workspace_witness_fail_closed(
    tmp_path: Path,
) -> None:
    cand_dir, judge_dir = _setup_deterministic_pair(tmp_path)

    # Boolean / fractional repeats and non-numeric / non-finite thresholds MUST raise ValueError (never TypeError).
    for bad_repeats in (True, False, 0, -2, 1.5, "2"):
        with pytest.raises(ValueError, match="repeats"):
            reverify_with_frozen_judge(
                candidate_workspace=cand_dir,
                judge_root=judge_dir,
                judge_command=[sys.executable, "judge.py"],
                repeats=bad_repeats,  # type: ignore[arg-type]
            )
    for bad_delta in (True, -0.1, float("nan"), float("inf"), "0.0"):
        with pytest.raises(ValueError, match="max_score_delta"):
            reverify_with_frozen_judge(
                candidate_workspace=cand_dir,
                judge_root=judge_dir,
                judge_command=[sys.executable, "judge.py"],
                max_score_delta=bad_delta,  # type: ignore[arg-type]
            )
    for bad_timeout in (True, 0.0, -5.0, float("nan"), float("inf"), "10"):
        with pytest.raises(ValueError, match="timeout_seconds"):
            reverify_with_frozen_judge(
                candidate_workspace=cand_dir,
                judge_root=judge_dir,
                judge_command=[sys.executable, "judge.py"],
                timeout_seconds=bad_timeout,  # type: ignore[arg-type]
            )
    for bad_expected in (True, float("nan"), float("inf"), "1098"):
        with pytest.raises(ValueError, match="expected_score"):
            reverify_with_frozen_judge(
                candidate_workspace=cand_dir,
                judge_root=judge_dir,
                judge_command=[sys.executable, "judge.py"],
                expected_score=bad_expected,  # type: ignore[arg-type]
            )

    # Sealed bundle with a workspace witness MUST validate parameter bounds even when witness fails,
    # and MUST fail closed on workspace tampering before executing any judge pass.
    bundle = _make_sealed_bench_ckpt_bundle(tmp_path / "ws_witness_bundle")
    ckpt_path = bundle / "checkpoint.json"
    ckpt = json.loads(ckpt_path.read_text(encoding="utf-8"))
    sol_bytes = (bundle / "components" / "workspace" / "solution.py").read_bytes()
    ckpt["artifact_witness"]["workspace"] = [
        {"path": "", "kind": "directory", "mode": 448},
        {
            "path": "solution.py",
            "kind": "file",
            "mode": 420,
            "size": len(sol_bytes),
            "sha256": hashlib.sha256(sol_bytes).hexdigest(),
        },
    ]
    ckpt_path.write_text(json.dumps(ckpt, indent=2), encoding="utf-8")

    # Clean workspace witness passes self-verification.
    clean_rep = reverify_bench_ckpt_bundle(bundle_dir=bundle, repeats=2)
    assert clean_rep["passed"] is True
    assert clean_rep["judge_integrity"]["bundle_witness_ok"] is True

    # Tampered workspace fails closed BEFORE judge execution.
    (bundle / "components" / "workspace" / "solution.py").write_text("SCORE = 1098\n# tampered\n", encoding="utf-8")
    tampered_ws = reverify_bench_ckpt_bundle(bundle_dir=bundle, repeats=2)
    assert tampered_ws["passed"] is False
    assert tampered_ws["judge_integrity"]["bundle_witness_ok"] is False
    assert tampered_ws["reverification"]["repeats_executed"] == 0
    assert any(r.startswith("bundle_workspace_witness_mismatch:") for r in tampered_ws["failure_reasons"])

    # Invalid expected_score on a tampered bundle MUST still raise ValueError rather than emit NaN JSON.
    with pytest.raises(ValueError, match="expected_score"):
        reverify_bench_ckpt_bundle(bundle_dir=bundle, repeats=2, expected_score=float("nan"))

    # Post-continuation candidate_workspace override still bypasses the sealed workspace witness as designed.
    post_ws = tmp_path / "post_ws_ok"
    post_ws.mkdir()
    (post_ws / "solution.py").write_text("SCORE = 1050\n", encoding="utf-8")
    override_rep = reverify_bench_ckpt_bundle(bundle_dir=bundle, candidate_workspace=post_ws, repeats=2)
    assert override_rep["passed"] is True
    assert override_rep["reverification"]["scores"] == [1050.0, 1050.0]
