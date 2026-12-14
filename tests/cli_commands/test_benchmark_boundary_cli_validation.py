"""Regression tests for fail-closed CLI input validation across benchmark boundary, continuation, and rebalance commands."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
import sys

import pytest

from loopx.capabilities.benchmark_toolkit import reward_contract, traex_evidence
from loopx.cli import main
from loopx.cli_commands.benchmark_boundary import read_benchmark_json_object


def _run_benchmark_cli(
    capsys: pytest.CaptureFixture[str],
    argv: list[str],
) -> tuple[int, dict[str, object]]:
    rc = main(["--format", "json", "benchmark", *argv])
    out = capsys.readouterr().out
    return rc, json.loads(out)


def test_read_benchmark_json_object_validation_and_positive_controls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(ValueError, match="must not be empty"):
        read_benchmark_json_object("", "--spec-json")
    with pytest.raises(ValueError, match="must not be empty"):
        read_benchmark_json_object("   ", "--spec-json")
    with pytest.raises(ValueError, match="regular file"):
        read_benchmark_json_object(str(tmp_path), "--spec-json")

    arr_file = tmp_path / "arr.json"
    arr_file.write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(TypeError, match="JSON object"):
        read_benchmark_json_object(str(arr_file), "--spec-json")

    big_file = tmp_path / "big.json"
    big_file.write_text('{"k": "1234567890"}', encoding="utf-8")
    with pytest.raises(ValueError, match="exceeds maximum size"):
        read_benchmark_json_object(str(big_file), "--spec-json", max_bytes=8)

    # Stdin size bound and valid stdin read.
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"k": "1234567890"}'))
    with pytest.raises(ValueError, match="exceeds maximum size"):
        read_benchmark_json_object("-", "--spec-json", max_bytes=8)

    monkeypatch.setattr(sys, "stdin", io.StringIO('{"ok": true}'))
    assert read_benchmark_json_object("-", "--spec-json") == {"ok": True}

    # Positive control: ~ expansion and UTF-8 BOM.
    monkeypatch.setenv("HOME", str(tmp_path))
    bom_file = tmp_path / "bom.json"
    bom_file.write_bytes(b'\xef\xbb\xbf{"ok": true}')
    assert read_benchmark_json_object("~/bom.json", "--spec-json") == {"ok": True}


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX FIFO and ~user expansion")
def test_read_benchmark_json_object_rejects_fifo_and_unknown_tilde_user(tmp_path: Path) -> None:
    fifo_path = tmp_path / "input.fifo"
    os.mkfifo(fifo_path)
    with pytest.raises(ValueError, match="regular file"):
        read_benchmark_json_object(str(fifo_path), "--spec-json")
    with pytest.raises(ValueError, match="unknown user home"):
        read_benchmark_json_object("~nonexistent_loopx_user_1214/spec.json", "--spec-json")


@pytest.mark.parametrize(
    "bad_path",
    [
        "",
        "   ",
        pytest.param(
            "~nonexistent_loopx_user_1214/inv.json",
            marks=pytest.mark.skipif(sys.platform == "win32", reason="POSIX ~user expansion"),
        ),
    ],
)
def test_rebalance_plan_rejects_invalid_paths_without_traceback(
    capsys: pytest.CaptureFixture[str], bad_path: str
) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["--format", "json", "benchmark", "rebalance-plan", "--inventory-json", bad_path])
    assert excinfo.value.code == 2
    assert "invalid benchmark rebalance inventory" in capsys.readouterr().err


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX FIFO")
def test_rebalance_plan_rejects_fifo_without_blocking(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    fifo_path = tmp_path / "inv.fifo"
    os.mkfifo(fifo_path)
    with pytest.raises(SystemExit) as excinfo:
        main(["--format", "json", "benchmark", "rebalance-plan", "--inventory-json", str(fifo_path)])
    assert excinfo.value.code == 2
    assert "invalid benchmark rebalance inventory" in capsys.readouterr().err


@pytest.mark.parametrize(
    "bad_path",
    [
        "",
        "   ",
        pytest.param(
            "~nonexistent_loopx_user_1214/prog.json",
            marks=pytest.mark.skipif(sys.platform == "win32", reason="POSIX ~user expansion"),
        ),
    ],
)
def test_continuation_decision_rejects_invalid_paths_without_traceback(
    capsys: pytest.CaptureFixture[str], bad_path: str
) -> None:
    rc, payload = _run_benchmark_cli(
        capsys,
        [
            "continuation-decision",
            "--progress-json",
            bad_path,
            "--expected-first-prompt-sha256",
            "a" * 64,
            "--observed-first-prompt-sha256",
            "a" * 64,
            "--expected-total-unit-count",
            "1",
            "--previous-completed-unit-count",
            "0",
            "--completed-segment-count",
            "0",
            "--max-agent-segments",
            "1",
            "--elapsed-ms",
            "0",
            "--total-budget-ms",
            "1000",
        ],
    )
    assert rc == 1
    assert payload["ok"] is False
    assert payload["decision"] == "input_invalid"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX FIFO")
def test_continuation_decision_rejects_fifo_without_blocking(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    fifo_path = tmp_path / "prog.fifo"
    os.mkfifo(fifo_path)
    rc, payload = _run_benchmark_cli(
        capsys,
        [
            "continuation-decision",
            "--progress-json",
            str(fifo_path),
            "--expected-first-prompt-sha256",
            "a" * 64,
            "--observed-first-prompt-sha256",
            "a" * 64,
            "--expected-total-unit-count",
            "1",
            "--previous-completed-unit-count",
            "0",
            "--completed-segment-count",
            "0",
            "--max-agent-segments",
            "1",
            "--elapsed-ms",
            "0",
            "--total-budget-ms",
            "1000",
        ],
    )
    assert rc == 1
    assert payload["ok"] is False
    assert payload["decision"] == "input_invalid"


@pytest.mark.parametrize(
    "bad_path",
    [
        "",
        "   ",
        pytest.param(
            "~nonexistent_loopx_user_1214/spec.json",
            marks=pytest.mark.skipif(sys.platform == "win32", reason="POSIX ~user expansion"),
        ),
    ],
)
def test_four_arm_contract_rejects_invalid_paths_without_traceback(
    capsys: pytest.CaptureFixture[str], bad_path: str
) -> None:
    rc, payload = _run_benchmark_cli(
        capsys,
        ["four-arm-contract", "--spec-json", bad_path, "--require-qualified"],
    )
    assert rc == 1
    assert payload["qualified"] is False
    assert payload["reason_code"] == "four_arm_contract_input_invalid"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX ~user expansion")
def test_cost_attribution_and_treatment_continuation_reject_unknown_tilde_user(
    capsys: pytest.CaptureFixture[str],
) -> None:
    rc, payload = _run_benchmark_cli(
        capsys,
        [
            "cost-attribution",
            "--model",
            "gpt-5",
            "--usage-json",
            "~nonexistent_loopx_user_1214/usage.json",
        ],
    )
    assert rc == 1
    assert payload["ok"] is False

    rc, payload = _run_benchmark_cli(
        capsys,
        [
            "treatment-continuation-receipt",
            "--observation-json",
            "~nonexistent_loopx_user_1214/obs.json",
        ],
    )
    assert rc == 1
    assert payload["ok"] is False
    assert payload["classification"] == "input_invalid"


def test_integrity_qualification_rejects_blank_optional_paths_and_multiple_stdin(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    traj = tmp_path / "traj.json"
    traj.write_text('{"steps": []}', encoding="utf-8")
    att = tmp_path / "att.json"
    att.write_text('{"runner": "test"}', encoding="utf-8")

    # Explicit blank --policy-json must fail closed instead of silently falling back to None.
    rc, payload = _run_benchmark_cli(
        capsys,
        [
            "integrity-qualification",
            "--trajectory-json",
            str(traj),
            "--runtime-attestation-json",
            str(att),
            "--policy-json",
            "",
        ],
    )
    assert rc == 1
    assert payload["ok"] is False
    assert payload["classification"] == "trajectory_audit_input_invalid"

    # Explicit blank --restricted-access-adjudication-json must fail closed.
    rc, payload = _run_benchmark_cli(
        capsys,
        [
            "integrity-qualification",
            "--trajectory-json",
            str(traj),
            "--runtime-attestation-json",
            str(att),
            "--restricted-access-adjudication-json",
            "   ",
        ],
    )
    assert rc == 1
    assert payload["ok"] is False
    assert payload["classification"] == "trajectory_audit_input_invalid"

    # Multiple stdin streams must fail closed.
    rc, payload = _run_benchmark_cli(
        capsys,
        [
            "integrity-qualification",
            "--trajectory-json",
            "-",
            "--runtime-attestation-json",
            "-",
        ],
    )
    assert rc == 1
    assert payload["ok"] is False
    assert payload["classification"] == "trajectory_audit_input_invalid"


def test_verify_verifier_reward_cli_and_file_validation(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # '-' must return structured fail-closed receipt instead of uncaught ValueError traceback.
    rc, payload = _run_benchmark_cli(
        capsys,
        ["verify-verifier-reward", "-", "--require-valid"],
    )
    assert rc == 1
    assert payload["ok"] is False
    assert payload["valid"] is False
    assert payload["reason_code"] == "reward_file_invalid"

    # Blank path and directory fail closed.
    for bad in ("", "   ", str(tmp_path)):
        rc, payload = _run_benchmark_cli(
            capsys,
            ["verify-verifier-reward", bad, "--require-valid"],
        )
        assert rc == 1
        assert payload["valid"] is False
        assert payload["reason_code"] == "reward_file_invalid"

    # Oversized reward file fails closed.
    big = tmp_path / "big_reward.json"
    big.write_text('{"reward": 1.0' + (" " * 64) + "}", encoding="utf-8")
    monkeypatch.setattr(reward_contract, "REWARD_MAX_FILE_BYTES", 16)
    rc, payload = _run_benchmark_cli(
        capsys,
        ["verify-verifier-reward", str(big), "--require-valid"],
    )
    assert rc == 1
    assert payload["valid"] is False
    assert payload["reason_code"] == "reward_file_invalid"
    monkeypatch.setattr(reward_contract, "REWARD_MAX_FILE_BYTES", 1 * 1024 * 1024)

    # Positive control: valid ~/reward.json with UTF-8 BOM.
    monkeypatch.setenv("HOME", str(tmp_path))
    good = tmp_path / "reward.json"
    good.write_bytes(b'\xef\xbb\xbf{"reward": 1.0}')
    rc, payload = _run_benchmark_cli(
        capsys,
        ["verify-verifier-reward", "~/reward.json", "--require-valid"],
    )
    assert rc == 0
    assert payload["ok"] is True
    assert payload["valid"] is True
    assert payload["reason_code"] == "ok"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX FIFO and ~user expansion")
def test_verify_verifier_reward_rejects_fifo_and_unknown_tilde_user(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    fifo_path = tmp_path / "reward.fifo"
    os.mkfifo(fifo_path)
    rc, payload = _run_benchmark_cli(
        capsys,
        ["verify-verifier-reward", str(fifo_path), "--require-valid"],
    )
    assert rc == 1
    assert payload["reason_code"] == "reward_file_invalid"

    rc, payload = _run_benchmark_cli(
        capsys,
        [
            "verify-verifier-reward",
            "~nonexistent_loopx_user_1214/reward.json",
            "--require-valid",
        ],
    )
    assert rc == 1
    assert payload["reason_code"] == "reward_file_invalid"


def test_traex_evidence_rejects_blank_directory_oversized_and_bad_paths(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    atif_out = tmp_path / "atif.json"
    route_out = tmp_path / "route.json"
    src = tmp_path / "src.jsonl"
    src.write_text('{"type": "thread.started", "thread_id": "t1"}\n', encoding="utf-8")

    # Blank --route-source-jsonl must fail closed.
    rc, payload = _run_benchmark_cli(
        capsys,
        [
            "traex-evidence",
            "--source-jsonl",
            str(src),
            "--route-source-jsonl",
            "",
            "--atif-output",
            str(atif_out),
            "--route-receipt-output",
            str(route_out),
            "--requested-model",
            "gpt-5",
        ],
    )
    assert rc == 1
    assert payload["ok"] is False
    assert payload["status"] == "input_invalid"

    # Directory source fails closed.
    rc, payload = _run_benchmark_cli(
        capsys,
        [
            "traex-evidence",
            "--source-jsonl",
            str(tmp_path),
            "--atif-output",
            str(atif_out),
            "--route-receipt-output",
            str(route_out),
            "--requested-model",
            "gpt-5",
        ],
    )
    assert rc == 1
    assert payload["ok"] is False
    assert payload["status"] == "input_invalid"

    # Oversized JSONL fails closed.
    monkeypatch.setattr(traex_evidence, "TRAE_MAX_JSONL_BYTES", 8)
    rc, payload = _run_benchmark_cli(
        capsys,
        [
            "traex-evidence",
            "--source-jsonl",
            str(src),
            "--atif-output",
            str(atif_out),
            "--route-receipt-output",
            str(route_out),
            "--requested-model",
            "gpt-5",
        ],
    )
    assert rc == 1
    assert payload["ok"] is False
    assert payload["status"] == "input_invalid"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX FIFO and ~user expansion")
def test_traex_evidence_rejects_fifo_and_unknown_tilde_user(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    atif_out = tmp_path / "atif.json"
    route_out = tmp_path / "route.json"
    fifo_path = tmp_path / "src.fifo"
    os.mkfifo(fifo_path)

    for bad_src in (str(fifo_path), "~nonexistent_loopx_user_1214/src.jsonl"):
        rc, payload = _run_benchmark_cli(
            capsys,
            [
                "traex-evidence",
                "--source-jsonl",
                bad_src,
                "--atif-output",
                str(atif_out),
                "--route-receipt-output",
                str(route_out),
                "--requested-model",
                "gpt-5",
            ],
        )
        assert rc == 1
        assert payload["ok"] is False
        assert payload["status"] == "input_invalid"
