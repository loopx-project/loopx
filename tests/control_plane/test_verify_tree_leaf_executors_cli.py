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
        # Baseline has >1% jitter on probe (100 vs 104), then real monotonic wall-time
        # linear drift (+20/sec) with asymmetric arm durations (A sleeps 120ms, B sleeps 10ms);
        # candidate improves by -10 relative to baseline at every wall-clock timestamp.
        measure_script = (
            "import json, pathlib, sys, time; "
            "role = sys.argv[1]; "
            f"p = pathlib.Path({str(counter_file)!r}); "
            "raw = p.read_text().strip().split(','); "
            "n = int(raw[0]); "
            "t0 = float(raw[1]) if len(raw) > 1 else time.monotonic(); "
            "p.write_text(f'{n + 1},{t0}'); "
            "time.sleep(0.12 if role == 'A' else 0.01); "
            "elapsed = time.monotonic() - t0; "
            "val = (100.0 if n == 0 else 104.0) if n < 2 else ((100.0 if role == 'A' else 90.0) + elapsed * 20.0); "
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
        assert receipt["abba_summary"]["timestamps_comparable"] is True
        assert abs(receipt["signed_improvement"] - 10.0) < 1.0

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


@pytest.mark.parametrize("strategy", [None, "auto", "single_shot", "paired_abba"])
def test_leaf_executor_cli_rejects_candidate_only_without_baseline(
    strategy: str | None,
) -> None:
    payload: dict[str, object] = {
        "higherIsBetter": True,
        "candidateCommand": {
            "argv": [sys.executable, "-c", "print(42.0)"],
        },
    }
    if strategy is not None:
        payload["strategy"] = strategy
    proc = _run_leaf_cli("run-paired-abba", payload)
    assert proc.returncode != 0
    out = json.loads(proc.stdout)
    assert out["ok"] is False
    assert out.get("verdict") != "improved"


@pytest.mark.parametrize(("sleep_a", "sleep_b"), [(0.12, 0.01), (0.01, 0.12)])
def test_leaf_executor_cli_cancels_asymmetric_duration_linear_drift(
    tmp_path: Path, sleep_a: float, sleep_b: float
) -> None:
    t0_file = tmp_path / "t0.txt"
    # Pure linear wall-clock drift identical for both arms (true delta == 0).
    drift_script = (
        "import json, pathlib, sys, time; "
        "delay = float(sys.argv[1]); "
        f"p = pathlib.Path({str(t0_file)!r}); "
        "t0 = float(p.read_text()) if p.exists() else time.monotonic(); "
        "p.write_text(str(t0)); "
        "time.sleep(delay); "
        "print(json.dumps({'score': 100.0 + (time.monotonic() - t0) * 50.0}))"
    )
    proc = _run_leaf_cli(
        "run-paired-abba",
        {
            "strategy": "paired_abba",
            "higherIsBetter": True,
            "rounds": 2,
            "baselineCommand": {
                "argv": [sys.executable, "-c", drift_script, str(sleep_a)],
                "metricExtractor": {"kind": "json_field", "path": "score"},
            },
            "candidateCommand": {
                "argv": [sys.executable, "-c", drift_script, str(sleep_b)],
                "metricExtractor": {"kind": "json_field", "path": "score"},
            },
        },
    )
    assert proc.returncode == 1, proc.stdout + proc.stderr
    receipt = json.loads(proc.stdout)
    assert receipt["ok"] is False
    assert receipt["verdict"] == "inconclusive_noise"
    assert receipt["abba_summary"]["timestamps_comparable"] is True
    assert abs(receipt["signed_improvement"]) < 1.5


@pytest.mark.parametrize(("sleep_a", "sleep_b"), [(0.02, 0.24), (0.24, 0.02)])
def test_leaf_executor_cli_auto_low_snr_escalates_asymmetric_linear_drift(
    tmp_path: Path, sleep_a: float, sleep_b: float
) -> None:
    t0_file = tmp_path / "t0_auto.txt"
    # Identical pure linear wall-clock drift on a large baseline (2-sample spread << 1%)
    # with 1:12 asymmetric arm durations and supported low minSignalToNoise = 0.5.
    drift_script = (
        "import json, pathlib, sys, time; "
        "delay = float(sys.argv[1]); "
        f"p = pathlib.Path({str(t0_file)!r}); "
        "t0 = float(p.read_text()) if p.exists() else time.monotonic(); "
        "p.write_text(str(t0)); "
        "time.sleep(delay); "
        "print(json.dumps({'score': 10000.0 + (time.monotonic() - t0) * 20.0}))"
    )
    proc = _run_leaf_cli(
        "run-paired-abba",
        {
            "strategy": "auto",
            "higherIsBetter": True,
            "rounds": 2,
            "minSignalToNoise": 0.5,
            "baselineCommand": {
                "argv": [sys.executable, "-c", drift_script, str(sleep_a)],
                "metricExtractor": {"kind": "json_field", "path": "score"},
            },
            "candidateCommand": {
                "argv": [sys.executable, "-c", drift_script, str(sleep_b)],
                "metricExtractor": {"kind": "json_field", "path": "score"},
            },
        },
    )
    assert proc.returncode == 1, proc.stdout + proc.stderr
    receipt = json.loads(proc.stdout)
    assert receipt["ok"] is False
    assert receipt["variance_probe"]["exceeded_threshold"] is False
    assert receipt["executed_strategy"] == "paired_abba"
    assert receipt["escalated_from_single_shot"] is True
    assert receipt["verdict"] == "inconclusive_noise"
    assert receipt["abba_summary"]["timestamps_comparable"] is True
    assert abs(receipt["signed_improvement"]) < 1.0
