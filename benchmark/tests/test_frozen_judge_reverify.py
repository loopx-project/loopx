"""Tests for isolated frozen-judge re-verification and double clean-restore score parity."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from benchmark.runtime.frozen_judge_reverify import (
    SCHEMA_VERSION,
    compute_frozen_judge_digest,
    render_frozen_judge_reverify_markdown,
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
