#!/usr/bin/env python3
"""Offline public smoke for benchmark.runtime.frozen_judge_reverify.

Verifies:
1. Relocation-invariant frozen-judge SHA-256 sealing.
2. Double clean-restore 100% score parity with verifier_reward_contract_v0 validation.
3. Fail-closed CLI exit code 2 when a candidate workspace tampers with judge files.
4. Zero host-path or private-text leakage in JSON and Markdown outputs.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from benchmark.runtime.frozen_judge_reverify import compute_frozen_judge_digest  # noqa: E402
from loopx.public_safe_text import TEXT_OWNER_CATEGORIES, classify_private_text  # noqa: E402


def main() -> int:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT)

    with tempfile.TemporaryDirectory(prefix="frozen-judge-smoke-") as tmp_dir:
        tmp = Path(tmp_dir)
        judge_dir = tmp / "sealed_judge"
        cand_dir = tmp / "clean_candidate"
        tampered_dir = tmp / "tampered_candidate"
        judge_dir.mkdir()
        cand_dir.mkdir()
        tampered_dir.mkdir()

        judge_src = (
            "import json\n"
            "from pathlib import Path\n"
            "cycles = int(Path('solution.txt').read_text(encoding='utf-8').strip())\n"
            "Path('reward.json').write_text(json.dumps({'cycles': cycles, 'score': float(cycles)}), encoding='utf-8')\n"
            "print(json.dumps({'cycles': cycles}))\n"
        )
        (judge_dir / "judge.py").write_text(judge_src, encoding="utf-8")
        (cand_dir / "solution.txt").write_text("1098\n", encoding="utf-8")
        (tampered_dir / "solution.txt").write_text("1098\n", encoding="utf-8")
        (tampered_dir / "judge.py").write_text("print('{\"cycles\": 1}')\n", encoding="utf-8")

        digest, count = compute_frozen_judge_digest(judge_dir, judge_relpaths=["judge.py"])
        assert count == 1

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
                "--repeats",
                "2",
                "--score-mode",
                "reward_file",
                "--reward-file",
                "reward.json",
                "--score-key",
                "cycles",
                "--candidate-label",
                "smoke-vliw-1098",
                "--judge-label",
                "smoke-frozen-judge",
                "--",
                sys.executable,
                "judge.py",
            ],
            capture_output=True,
            text=True,
            check=True,
            env=env,
        )
        payload = json.loads(ok_proc.stdout)
        assert payload["passed"] is True
        assert payload["reverification"]["scores"] == [1098.0, 1098.0]
        assert payload["reverification"]["reward_contract_ok"] is True
        assert str(tmp) not in ok_proc.stdout
        assert classify_private_text(ok_proc.stdout, categories=TEXT_OWNER_CATEGORIES) is None

        md_proc = subprocess.run(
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
            check=True,
            env=env,
        )
        assert "## Clean-Restore Score Parity" in md_proc.stdout
        assert classify_private_text(md_proc.stdout, categories=TEXT_OWNER_CATEGORIES) is None

        tamper_proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "benchmark.runtime.frozen_judge_reverify",
                "--candidate-workspace",
                str(tampered_dir),
                "--judge-root",
                str(judge_dir),
                "--judge-relpath",
                "judge.py",
                "--expected-judge-digest",
                digest,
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
        assert tamper_proc.returncode == 2
        tamper_payload = json.loads(tamper_proc.stdout)
        assert tamper_payload["passed"] is False
        assert "candidate_judge_tampered" in tamper_payload["failure_reasons"]
        assert tamper_payload["reverification"]["scores"] == [1098.0, 1098.0]

        # External judge layout with bench_ckpt placeholders & fail-closed passed=False check.
        ext_judge = tmp / "external_judge"
        ext_judge.mkdir()
        (ext_judge / "scorer.py").write_text(
            "import json, sys\n"
            "from pathlib import Path\n"
            "sol = [a for a in sys.argv[1:] if a.startswith('--solution=')][0].split('=', 1)[1]\n"
            "val = int(Path(sol).read_text(encoding='utf-8').strip())\n"
            "print(json.dumps({'score': float(val), 'passed': False}))\n",
            encoding="utf-8",
        )
        fail_pass_proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "benchmark.runtime.frozen_judge_reverify",
                "--candidate-workspace",
                str(cand_dir),
                "--judge-root",
                str(ext_judge),
                "--judge-layout",
                "external",
                "--score-mode",
                "stdout_json",
                "--",
                "{PYTHON}",
                "{EXTERNAL_STATE}/scorer.py",
                "--solution={WORKSPACE}/solution.txt",
            ],
            capture_output=True,
            text=True,
            check=False,
            env=env,
        )
        assert fail_pass_proc.returncode == 2
        fail_pass_payload = json.loads(fail_pass_proc.stdout)
        assert fail_pass_payload["passed"] is False
        assert fail_pass_payload["reverification"]["all_judge_passed"] is False
        assert "judge_reported_failed" in fail_pass_payload["failure_reasons"]
        assert classify_private_text(fail_pass_proc.stdout, categories=TEXT_OWNER_CATEGORIES) is None

    print("benchmark-frozen-judge-reverify-smoke: PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
