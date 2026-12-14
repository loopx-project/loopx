from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from loopx.cli import main as cli_main


def _run_entrypoint(*args: str, env: dict[str, str] | None = None, input_text: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "loopx.entrypoint", "--format", "json", "benchmark", *args],
        input=input_text,
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
        env=env,
    )


def _sample_board_row() -> dict[str, object]:
    return {
        "schema_version": "benchmark_experiment_board_row_v0",
        "benchmark_id": "fixture-swe@1",
        "study_id": "native-goal-study",
        "case_id": "case-12",
        "run_id": "baseline-12",
        "arm_id": "native-goal",
        "arm_role": "baseline",
        "attempt": 1,
        "status": "completed",
        "observed_at": "2026-12-14T12:00:00+00:00",
        "model_id": "solver-model-v1",
        "protocol_id": "runner-v21",
        "comparison_protocol_id": "native-goal-corrected-v1",
        "claim_scope": "matched_study",
        "primary_metric": "feature_pass",
        "guardrail_metrics": ["preservation_pass"],
        "metrics": {
            "feature_pass": {"value": 10, "total": 10, "higher_is_better": True},
            "preservation_pass": {"value": 10, "total": 10, "higher_is_better": True},
        },
        "countability": {
            "integrity_qualified": True,
            "official_result_present": True,
            "score_countable": True,
        },
        "treatment_fidelity": "not_applicable",
        "effort": {
            "duration_ms": 1000,
            "agent_steps": 10,
            "estimated_cost_usd": 0.25,
        },
        "insight": {
            "status": "complete",
            "classification": "boundary-mismatch",
            "artifact_ref": "case-12-insight.json",
        },
    }


@pytest.mark.parametrize(
    "args",
    [
        ["resource-headroom-probe", "--output", ""],
        ["resource-headroom-probe", "--output", "   "],
        ["resource-headroom-probe", "--output", "bad\x1fout.json"],
        ["resource-headroom-probe", "--persistent-path", ""],
        ["resource-headroom-probe", "--persistent-path", "   "],
        ["resource-headroom-probe", "--temporary-path", ""],
        ["resource-headroom-probe", "--temporary-path", "   "],
    ],
)
def test_resource_headroom_probe_rejects_blank_and_control_paths(args: list[str]) -> None:
    proc = _run_entrypoint(*args)
    assert proc.returncode == 2
    assert "Traceback" not in proc.stderr


def test_resource_headroom_probe_rejects_nul_in_process() -> None:
    with pytest.raises(SystemExit) as exc:
        cli_main(["--format", "json", "benchmark", "resource-headroom-probe", "--output", "bad\x00out.json"])
    assert exc.value.code == 2


def test_resource_headroom_probe_output_target_guards_and_tilde_positive(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Directory target rejected before writing
    dir_target = tmp_path / "out-dir"
    dir_target.mkdir()
    proc = _run_entrypoint("resource-headroom-probe", "--output", str(dir_target))
    assert proc.returncode == 2
    assert "Traceback" not in proc.stderr

    # Broken symlink rejected
    broken = tmp_path / "broken-out.json"
    broken.symlink_to(tmp_path / "missing.json")
    proc = _run_entrypoint("resource-headroom-probe", "--output", str(broken))
    assert proc.returncode == 2

    # Non-directory parent rejected
    blocker = tmp_path / "blocker.txt"
    blocker.write_text("x", encoding="utf-8")
    proc = _run_entrypoint("resource-headroom-probe", "--output", str(blocker / "out.json"))
    assert proc.returncode == 2

    if os.name == "posix":
        # Unknown ~user fails cleanly without RuntimeError traceback
        for flag in ("--output", "--persistent-path", "--temporary-path"):
            proc = _run_entrypoint("resource-headroom-probe", flag, "~loopx-missing-user-xyz/target")
            assert proc.returncode == 2
            assert "Traceback" not in proc.stderr

        # FIFO output target rejected without blocking
        fifo = tmp_path / "out.fifo"
        os.mkfifo(fifo)
        proc = _run_entrypoint("resource-headroom-probe", "--output", str(fifo))
        assert proc.returncode == 2
        assert "Traceback" not in proc.stderr

    # Positive control: isolated HOME tilde path with trailing space writes cleanly
    home_dir = tmp_path / "isolated-home"
    out_dir = home_dir / "receipts"
    out_dir.mkdir(parents=True)
    env = {**os.environ, "HOME": str(home_dir), "USERPROFILE": str(home_dir)}
    proc = _run_entrypoint("resource-headroom-probe", "--output", "~/receipts/headroom.json ", env=env)
    assert proc.returncode == 0, proc.stderr
    written = json.loads((out_dir / "headroom.json ").read_text(encoding="utf-8"))
    assert written["schema_version"] == "benchmark_resource_headroom_receipt_v0"


def test_concurrency_commands_reject_blank_fifo_and_unknown_tilde_inputs(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()

    # Blank --resource-headroom-json must NOT be silently skipped on admit/tune
    proc = _run_entrypoint(
        "concurrency-admit",
        "--goal-id",
        "g1",
        "--project",
        str(proj),
        "--run-id",
        "r1",
        "--case-id",
        "c1",
        "--arm-role",
        "baseline",
        "--resource-headroom-json",
        "",
    )
    assert proc.returncode == 2
    assert "Traceback" not in proc.stderr

    feedback = tmp_path / "feedback.json"
    feedback.write_text("{}", encoding="utf-8")
    proc = _run_entrypoint(
        "concurrency-tune",
        "--goal-id",
        "g1",
        "--project",
        str(proj),
        "--feedback-json",
        str(feedback),
        "--resource-headroom-json",
        "",
    )
    assert proc.returncode == 2

    # Blank --agent-id rejected
    proc = _run_entrypoint(
        "concurrency-configure",
        "--goal-id",
        "g1",
        "--project",
        str(proj),
        "--max-active-cases",
        "2",
        "--agent-id",
        "   ",
    )
    assert proc.returncode == 2

    # Directory & broken symlink JSON inputs rejected
    dir_in = tmp_path / "json-dir"
    dir_in.mkdir()
    proc = _run_entrypoint(
        "terminal-reconcile",
        "--goal-id",
        "g1",
        "--project",
        str(proj),
        "--request-json",
        str(dir_in),
    )
    assert proc.returncode == 2

    if os.name == "posix":
        # Unknown ~user fails cleanly without RuntimeError traceback
        proc = _run_entrypoint(
            "concurrency-admit",
            "--goal-id",
            "g1",
            "--project",
            str(proj),
            "--run-id",
            "r1",
            "--case-id",
            "c1",
            "--arm-role",
            "baseline",
            "--resource-headroom-json",
            "~loopx-missing-user-xyz/headroom.json",
        )
        assert proc.returncode == 2
        assert "Traceback" not in proc.stderr

        # POSIX FIFO must not hang on admit / tune / terminal-reconcile
        fifo = tmp_path / "input.fifo"
        os.mkfifo(fifo)
        for cmd in (
            [
                "concurrency-admit",
                "--goal-id",
                "g1",
                "--project",
                str(proj),
                "--run-id",
                "r1",
                "--case-id",
                "c1",
                "--arm-role",
                "baseline",
                "--resource-headroom-json",
                str(fifo),
            ],
            [
                "concurrency-tune",
                "--goal-id",
                "g1",
                "--project",
                str(proj),
                "--feedback-json",
                str(fifo),
            ],
            [
                "terminal-reconcile",
                "--goal-id",
                "g1",
                "--project",
                str(proj),
                "--request-json",
                str(fifo),
            ],
        ):
            proc = _run_entrypoint(*cmd)
            assert proc.returncode == 2
            assert "Traceback" not in proc.stderr


def test_experiment_board_rejects_blank_fifo_missing_source_and_unknown_tilde(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()

    # Blank --four-arm-contract-json must fail closed instead of returning ok=true
    proc = _run_entrypoint(
        "experiment-board-show",
        "--goal-id",
        "g1",
        "--project",
        str(proj),
        "--four-arm-contract-json",
        "",
    )
    assert proc.returncode == 2
    assert "Traceback" not in proc.stderr

    # Missing / directory / broken-symlink --source-ledger fails closed
    proc = _run_entrypoint(
        "experiment-board-reconcile",
        "--goal-id",
        "g1",
        "--project",
        str(proj),
        "--source-ledger",
        str(tmp_path / "missing-shard.jsonl"),
    )
    assert proc.returncode == 2

    shard_dir = tmp_path / "shard-dir"
    shard_dir.mkdir()
    proc = _run_entrypoint(
        "experiment-board-reconcile",
        "--goal-id",
        "g1",
        "--project",
        str(proj),
        "--source-ledger",
        str(shard_dir),
    )
    assert proc.returncode == 2

    broken_shard = tmp_path / "broken-shard.jsonl"
    broken_shard.symlink_to(tmp_path / "absent.jsonl")
    proc = _run_entrypoint(
        "experiment-board-reconcile",
        "--goal-id",
        "g1",
        "--project",
        str(proj),
        "--source-ledger",
        str(broken_shard),
    )
    assert proc.returncode == 2

    # Control chars in --benchmark-id / --study-id rejected
    proc = _run_entrypoint(
        "experiment-board-show",
        "--goal-id",
        "g1",
        "--project",
        str(proj),
        "--benchmark-id",
        "bad\x1fid",
    )
    assert proc.returncode == 2

    if os.name == "posix":
        # Unknown ~user fails cleanly without RuntimeError traceback
        for cmd in (
            [
                "experiment-board-show",
                "--goal-id",
                "g1",
                "--project",
                str(proj),
                "--four-arm-contract-json",
                "~loopx-missing-user-xyz/contract.json",
            ],
            [
                "experiment-board-upsert",
                "--goal-id",
                "g1",
                "--project",
                str(proj),
                "--row-json",
                "~loopx-missing-user-xyz/row.json",
            ],
            [
                "experiment-board-reconcile",
                "--goal-id",
                "g1",
                "--project",
                str(proj),
                "--source-ledger",
                "~loopx-missing-user-xyz/shard.jsonl",
            ],
        ):
            proc = _run_entrypoint(*cmd)
            assert proc.returncode == 2
            assert "Traceback" not in proc.stderr

        # POSIX FIFO must not hang on show / upsert / reconcile
        fifo = tmp_path / "board.fifo"
        os.mkfifo(fifo)
        for cmd in (
            [
                "experiment-board-show",
                "--goal-id",
                "g1",
                "--project",
                str(proj),
                "--four-arm-contract-json",
                str(fifo),
            ],
            [
                "experiment-board-upsert",
                "--goal-id",
                "g1",
                "--project",
                str(proj),
                "--row-json",
                str(fifo),
            ],
            [
                "experiment-board-reconcile",
                "--goal-id",
                "g1",
                "--project",
                str(proj),
                "--source-ledger",
                str(fifo),
            ],
        ):
            proc = _run_entrypoint(*cmd)
            assert proc.returncode == 2
            assert "Traceback" not in proc.stderr

    # Positive control: UTF-8 BOM + isolated HOME tilde path with trailing space succeeds via cli.main
    home_dir = tmp_path / "home"
    row_dir = home_dir / "rows"
    row_dir.mkdir(parents=True)
    row_file = row_dir / "row.json "
    row_file.write_bytes(b"\xef\xbb\xbf" + json.dumps(_sample_board_row()).encode("utf-8"))
    monkeypatch.setenv("HOME", str(home_dir))
    monkeypatch.setenv("USERPROFILE", str(home_dir))
    rc = cli_main(
        [
            "--format",
            "json",
            "benchmark",
            "experiment-board-upsert",
            "--goal-id",
            "g1",
            "--project",
            str(proj),
            "--row-json",
            "~/rows/row.json ",
        ]
    )
    assert rc == 0
