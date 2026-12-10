"""Black-box CLI integration tests for Stage-1C VerifyTree leaf executors."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import stat
import subprocess
import sys

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
LEAF_CLI = REPO_ROOT / "loopx" / "control_plane" / "verify_tree" / "leaf_executor_cli.ts"


def _run_leaf_cli(subcommand: str, payload: dict[str, object]) -> subprocess.CompletedProcess[str]:
    node = shutil.which("node")
    assert node is not None, "node is required to execute TypeScript control-plane CLI"
    return subprocess.run(
        [node, "--no-warnings", "--experimental-strip-types", str(LEAF_CLI), subcommand],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        check=False,
        timeout=30,
    )


def _unlock_tree(root: Path) -> None:
    if not root.exists():
        return
    for item in [root, *root.rglob("*")]:
        if item.is_symlink() or not item.is_dir():
            continue
        try:
            item.chmod(0o755)
        except OSError:
            pass


def test_leaf_executor_cli_seal_verify_and_run_paired_abba_end_to_end(tmp_path: Path) -> None:
    src = tmp_path / "holdout_src"
    dest = tmp_path / "sealed_dest"
    solver = tmp_path / "solver_worktree"
    src.mkdir()
    solver.mkdir()

    ro_eval = src / "holdout_cases.json"
    ro_eval.write_text(json.dumps({"cases": [10, 20]}), encoding="utf-8")
    ro_eval.chmod(0o444)

    try:
        # 1. Seal holdout out of tree via CLI.
        seal_proc = _run_leaf_cli(
            "seal",
            {
                "sealId": "cli-e2e-seal",
                "sourceRoot": str(src),
                "relativePaths": ["holdout_cases.json"],
                "sealDestinationRoot": str(dest),
                "solverWritableRoot": str(solver),
                "linkMode": "hardlink_strict",
            },
        )
        assert seal_proc.returncode == 0, seal_proc.stdout + seal_proc.stderr
        seal_out = json.loads(seal_proc.stdout)
        assert seal_out["ok"] is True
        manifest = seal_out["manifest"]
        assert manifest["files"][0]["link_strategy"] == "hardlink"

        # 2. Verify seal via CLI.
        verify_proc = _run_leaf_cli(
            "verify-seal",
            {"manifest": manifest, "solverWritableRoot": str(solver)},
        )
        assert verify_proc.returncode == 0, verify_proc.stdout + verify_proc.stderr
        assert json.loads(verify_proc.stdout)["ok"] is True

        # 3. Run auto-escalated paired_abba subprocess evaluation via CLI with seal bound.
        counter_file = tmp_path / "drift_counter.txt"
        counter_file.write_text("0", encoding="utf-8")
        # Baseline has >1% jitter on probe (100 vs 104), then linear drift +3 per step;
        # candidate improves by -10 relative to baseline at every step.
        measure_script = (
            "import json, pathlib, sys; "
            "role = sys.argv[1]; "
            f"p = pathlib.Path({str(counter_file)!r}); "
            "n = int(p.read_text()); "
            "p.write_text(str(n + 1)); "
            "val = (100.0 if n == 0 else 104.0) if n < 2 else ((100.0 if role == 'A' else 90.0) + n * 3.0); "
            "print(json.dumps({'latency_ms': val}))"
        )
        run_proc = _run_leaf_cli(
            "run-paired-abba",
            {
                "strategy": "auto",
                "higherIsBetter": False,
                "rounds": 2,
                "baselineCommand": {
                    "argv": [sys.executable, "-c", measure_script, "A"],
                    "metricExtractor": {"kind": "json_field", "path": "latency_ms"},
                },
                "candidateCommand": {
                    "argv": [sys.executable, "-c", measure_script, "B"],
                    "metricExtractor": {"kind": "json_field", "path": "latency_ms"},
                },
                "sealedHoldout": {
                    "manifest": manifest,
                    "solverWritableRoot": str(solver),
                },
            },
        )
        assert run_proc.returncode == 0, run_proc.stdout + run_proc.stderr
        receipt = json.loads(run_proc.stdout)
        assert receipt["ok"] is True
        assert receipt["executed_strategy"] == "paired_abba"
        assert receipt["escalated_from_single_shot"] is True
        assert receipt["verdict"] == "improved"
        assert receipt["seal_verified"] is True
        assert abs(receipt["signed_improvement"] - 10.0) < 1e-6

        # 4. Tamper with sealed directory -> verify-seal exits 1 with violations.
        sealed_root = Path(manifest["sealed_root"])
        sealed_root.chmod(0o755)
        (sealed_root / "leak.txt").write_text("tampered", encoding="utf-8")
        tamper_proc = _run_leaf_cli(
            "verify-seal",
            {"manifest": manifest, "solverWritableRoot": str(solver)},
        )
        assert tamper_proc.returncode == 1
        tamper_out = json.loads(tamper_proc.stdout)
        assert tamper_out["ok"] is False
        assert any("Unexpected injected file" in v for v in tamper_out["violations"])
    finally:
        _unlock_tree(dest)
        if ro_eval.exists():
            assert (ro_eval.stat().st_mode & 0o777) == stat.S_IMODE(0o444)
            ro_eval.chmod(0o644)


@pytest.mark.parametrize(
    ("subcommand", "payload"),
    [
        ("unknown-cmd", {}),
        ("verify-seal", {"manifest": "not-an-object"}),
        ("run-paired-abba", {"higherIsBetter": "yes"}),
    ],
)
def test_leaf_executor_cli_rejects_malformed_inputs_with_exit_code_2(
    subcommand: str, payload: dict[str, object]
) -> None:
    proc = _run_leaf_cli(subcommand, payload)
    assert proc.returncode == 2
    out = json.loads(proc.stdout)
    assert out["ok"] is False
