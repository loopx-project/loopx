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


@pytest.mark.parametrize(("work_a", "work_b"), [(0.12, 0.01), (0.01, 0.12)])
def test_leaf_executor_cli_cancels_asymmetric_duration_linear_drift(
    tmp_path: Path, work_a: float, work_b: float
) -> None:
    t0_file = tmp_path / "t0.txt"
    # Pure linear wall-clock drift identical for both arms (true delta == 0).
    # Busy-wait keeps CPU P/C-state uniform across asymmetric arm durations, and
    # flush + os._exit(0) eliminates variable Python teardown lag after sampling.
    drift_script = (
        "import json, os, pathlib, sys, time\n"
        "delay = float(sys.argv[1])\n"
        f"p = pathlib.Path({str(t0_file)!r})\n"
        "t0 = float(p.read_text()) if p.exists() else (lambda v: (p.write_text(str(v)), v)[1])(time.monotonic())\n"
        "end = time.monotonic() + delay\n"
        "while time.monotonic() < end:\n"
        "    pass\n"
        "sys.stdout.write(json.dumps({'score': 100.0 + (time.monotonic() - t0) * 50.0}) + '\\n')\n"
        "sys.stdout.flush()\n"
        "os._exit(0)\n"
    )
    proc = _run_leaf_cli(
        "run-paired-abba",
        {
            "strategy": "paired_abba",
            "higherIsBetter": True,
            "rounds": 2,
            "baselineCommand": {
                "argv": [sys.executable, "-c", drift_script, str(work_a)],
                "metricExtractor": {"kind": "json_field", "path": "score"},
            },
            "candidateCommand": {
                "argv": [sys.executable, "-c", drift_script, str(work_b)],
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


@pytest.mark.parametrize(("work_a", "work_b"), [(0.01, 0.12), (0.12, 0.01)])
def test_leaf_executor_cli_auto_low_snr_escalates_asymmetric_linear_drift(
    tmp_path: Path, work_a: float, work_b: float
) -> None:
    t0_file = tmp_path / "t0_auto.txt"
    # Identical pure linear wall-clock drift on a large baseline (2-sample spread << 1%)
    # with 1:12 asymmetric arm durations and supported low minSignalToNoise = 0.5.
    # Busy-wait + flush + os._exit(0) avoids OS sleep-state wake-up asymmetry between arms.
    drift_script = (
        "import json, os, pathlib, sys, time\n"
        "delay = float(sys.argv[1])\n"
        f"p = pathlib.Path({str(t0_file)!r})\n"
        "t0 = float(p.read_text()) if p.exists() else (lambda v: (p.write_text(str(v)), v)[1])(time.monotonic())\n"
        "end = time.monotonic() + delay\n"
        "while time.monotonic() < end:\n"
        "    pass\n"
        "sys.stdout.write(json.dumps({'score': 10000.0 + (time.monotonic() - t0) * 20.0}) + '\\n')\n"
        "sys.stdout.flush()\n"
        "os._exit(0)\n"
    )
    proc = _run_leaf_cli(
        "run-paired-abba",
        {
            "strategy": "auto",
            "higherIsBetter": True,
            "rounds": 2,
            "minSignalToNoise": 0.5,
            "baselineCommand": {
                "argv": [sys.executable, "-c", drift_script, str(work_a)],
                "metricExtractor": {"kind": "json_field", "path": "score"},
            },
            "candidateCommand": {
                "argv": [sys.executable, "-c", drift_script, str(work_b)],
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


@pytest.mark.parametrize("field", ["", "   ", " 0 "])
def test_regex_metric_distinguishes_absent_latency_from_zero(field: str) -> None:
    def command(value: str) -> dict[str, object]:
        return {
            "argv": [sys.executable, "-c", "import sys; print('latency,' + sys.argv[1] + ',ms')", value],
            "metricExtractor": {"kind": "regex", "pattern": r"^latency,([^,]*),ms$"},
        }

    proc = _run_leaf_cli("run-paired-abba", {
        "strategy": "paired_abba", "higherIsBetter": False, "rounds": 3,
        "baselineCommand": command("10"), "candidateCommand": command(field),
    })
    receipt = json.loads(proc.stdout)
    if field.strip():
        assert proc.returncode == 0 and receipt["ok"] is True
        assert receipt["candidate_value"] == 0 and receipt["verdict"] == "improved"
    else:
        assert proc.returncode == 1 and receipt["ok"] is False
        assert receipt["error_code"] == "leaf_executor_error"
        assert "candidate_value" not in receipt and "verdict" not in receipt


def test_leaf_executor_cli_metric_extractor_counterexample_and_valid_modes() -> None:
    baseline_cmd = [sys.executable, "-c", 'print(\'{"score": 10, "samples": 30}\')']
    regressed_cmd = [sys.executable, "-c", 'print(\'{"score": 9, "samples": 50}\')']
    improved_cmd = [sys.executable, "-c", 'print(\'{"score": 12, "samples": 50}\')']

    # 1. Valid json_field detects score regression (10 -> 9) as regressed with exit 1.
    reg_proc = _run_leaf_cli(
        "run-paired-abba",
        {
            "strategy": "single_shot",
            "higherIsBetter": True,
            "baselineCommand": {
                "argv": baseline_cmd,
                "metricExtractor": {"kind": "json_field", "path": "score"},
            },
            "candidateCommand": {
                "argv": regressed_cmd,
                "metricExtractor": {"kind": "json_field", "path": "score"},
            },
        },
    )
    assert reg_proc.returncode == 1, reg_proc.stdout + reg_proc.stderr
    reg_receipt = json.loads(reg_proc.stdout)
    assert reg_receipt["ok"] is False
    assert reg_receipt["verdict"] == "regressed"
    assert reg_receipt["baseline_value"] == 10
    assert reg_receipt["candidate_value"] == 9
    assert reg_receipt["signed_improvement"] == -1

    # 2. Valid json_field accepts a real score improvement (10 -> 12) with exit 0.
    imp_proc = _run_leaf_cli(
        "run-paired-abba",
        {
            "strategy": "single_shot",
            "higherIsBetter": True,
            "baselineCommand": {
                "argv": baseline_cmd,
                "metricExtractor": {"kind": "json_field", "path": "score"},
            },
            "candidateCommand": {
                "argv": improved_cmd,
                "metricExtractor": {"kind": "json_field", "path": "score"},
            },
        },
    )
    assert imp_proc.returncode == 0, imp_proc.stdout + imp_proc.stderr
    imp_receipt = json.loads(imp_proc.stdout)
    assert imp_receipt["ok"] is True
    assert imp_receipt["verdict"] == "improved"
    assert imp_receipt["signed_improvement"] == 2

    # 3. Valid regex extractor detects score regression (10 -> 9) despite larger samples (30 -> 50).
    regex_proc = _run_leaf_cli(
        "run-paired-abba",
        {
            "strategy": "single_shot",
            "higherIsBetter": True,
            "baselineCommand": {
                "argv": [sys.executable, "-c", "print('score=10 samples=30')"],
                "metricExtractor": {"kind": "regex", "pattern": r"score=([0-9.]+)", "group": 1},
            },
            "candidateCommand": {
                "argv": [sys.executable, "-c", "print('score=9 samples=50')"],
                "metricExtractor": {"kind": "regex", "pattern": r"score=([0-9.]+)", "group": 1},
            },
        },
    )
    assert regex_proc.returncode == 1, regex_proc.stdout + regex_proc.stderr
    regex_receipt = json.loads(regex_proc.stdout)
    assert regex_receipt["ok"] is False
    assert regex_receipt["verdict"] == "regressed"
    assert regex_receipt["signed_improvement"] == -1

    # 4. Explicit last_number and omitted metricExtractor both extract the trailing number (30 -> 50).
    for extractor in ({"kind": "last_number"}, None):
        baseline_spec: dict[str, object] = {"argv": baseline_cmd}
        candidate_spec: dict[str, object] = {"argv": regressed_cmd}
        if extractor is not None:
            baseline_spec["metricExtractor"] = extractor
            candidate_spec["metricExtractor"] = extractor
        ln_proc = _run_leaf_cli(
            "run-paired-abba",
            {
                "strategy": "single_shot",
                "higherIsBetter": True,
                "baselineCommand": baseline_spec,
                "candidateCommand": candidate_spec,
            },
        )
        assert ln_proc.returncode == 0, ln_proc.stdout + ln_proc.stderr
        ln_receipt = json.loads(ln_proc.stdout)
        assert ln_receipt["ok"] is True
        assert ln_receipt["baseline_value"] == 30
        assert ln_receipt["candidate_value"] == 50
        assert ln_receipt["signed_improvement"] == 20


@pytest.mark.parametrize(
    "bad_extractor",
    [
        {"kind": "json_key", "path": "score"},
        {"kind": "regexp", "pattern": r"score=([0-9.]+)"},
        {"kind": "json_field"},
        {"kind": "json_field", "field": "score"},
        {"kind": "json_field", "path": "   "},
        {"kind": "json_field", "path": "..."},
        {"kind": "regex"},
        {"kind": "regex", "pattern": ""},
        {"kind": "regex", "pattern": "[unclosed"},
        {"kind": "regex", "pattern": r"score=([0-9.]+)", "group": -1},
        {"kind": "regex", "pattern": r"score=([0-9.]+)", "group": 1.5},
        {"path": "score"},
        None,
        "last_number",
        ["last_number"],
    ],
)
def test_leaf_executor_cli_rejects_unrecognized_or_malformed_metric_extractor(
    bad_extractor: object,
) -> None:
    baseline_cmd = [sys.executable, "-c", 'print(\'{"score": 10, "samples": 30}\')']
    regressed_cmd = [sys.executable, "-c", 'print(\'{"score": 9, "samples": 50}\')']
    proc = _run_leaf_cli(
        "run-paired-abba",
        {
            "strategy": "single_shot",
            "higherIsBetter": True,
            "baselineCommand": {
                "argv": baseline_cmd,
                "metricExtractor": bad_extractor,
            },
            "candidateCommand": {
                "argv": regressed_cmd,
                "metricExtractor": bad_extractor,
            },
        },
    )
    assert proc.returncode == 2, proc.stdout + proc.stderr
    out = json.loads(proc.stdout)
    assert out["ok"] is False
    assert out["error_code"] == "invalid_paired_abba_input"
    assert out.get("verdict") != "improved"

    # Also reject when only candidateCommand carries the invalid extractor.
    cand_only_proc = _run_leaf_cli(
        "run-paired-abba",
        {
            "strategy": "single_shot",
            "higherIsBetter": True,
            "baselineCommand": {
                "argv": baseline_cmd,
                "metricExtractor": {"kind": "json_field", "path": "score"},
            },
            "candidateCommand": {
                "argv": regressed_cmd,
                "metricExtractor": bad_extractor,
            },
        },
    )
    assert cand_only_proc.returncode == 2, cand_only_proc.stdout + cand_only_proc.stderr
    cand_only_out = json.loads(cand_only_proc.stdout)
    assert cand_only_out["ok"] is False
    assert cand_only_out["error_code"] == "invalid_paired_abba_input"
    assert cand_only_out.get("verdict") != "improved"


@pytest.mark.parametrize(("field", "value"), [
    ("minSignalToNoise", "12"), ("minSignalToNoise", None), ("minSignalToNoise", -1),
    ("varianceThreshold", False), ("varianceThreshold", -0.1), ("varianceThreshold", "0"),
    ("rounds", "3"), ("rounds", True), ("rounds", 0), ("rounds", 1.5), ("rounds", 21),
    ("sealedHoldout", None), ("sealedHoldout", False), ("sealedHoldout", {}),
    ("sealedHoldout", {"ok": False, "manifest": {}}), ("sealedHoldout", {"manifest": []}),
    ("sealedHoldout", {"manifest": {}, "solverWritableRoot": " "}),
    ("sealedHoldout", {"manifest": {}, "solverWritableRoot": False}),
])
def test_invalid_measurement_options_rejected_before_sampling(
    tmp_path: Path, field: str, value: object,
) -> None:
    marker = tmp_path / "sampled"
    if field == "sealedHoldout" and value == {}:
        # Forward an actual failed seal receipt, as a caller chaining commands might.
        failure = _run_leaf_cli("seal", {"sealId": "fixture", "sourceRoot": str(tmp_path)})
        assert failure.returncode != 0
        value = json.loads(failure.stdout)
        assert value["ok"] is False and "manifest" not in value
    command = {"argv": [sys.executable, "-c",
                         "import sys, pathlib; pathlib.Path(sys.argv[1]).touch(); print(10)", str(marker)]}
    result = _run_leaf_cli("run-paired-abba", {
        "higherIsBetter": True, "candidateCommand": command, "baselineCommand": command,
        field: value,
    })
    assert not marker.exists()
    assert result.returncode == 2
    output = json.loads(result.stdout)
    assert output["error_code"] == "invalid_paired_abba_input"
    assert field in output["error"]
