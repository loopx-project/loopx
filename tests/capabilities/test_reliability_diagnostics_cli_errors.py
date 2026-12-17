from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from loopx.capabilities.reliability_diagnostics import (
    FIXTURE_GOAL_ID,
    append_ledger_records,
    ledger_path,
    run_dsh_fixture,
)


def _run_cli(
    args: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "loopx.cli", "--format", "json", *args],
        cwd=str(cwd),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _assert_cli_error(
    completed: subprocess.CompletedProcess[str],
    *,
    expected_substring: str | None = None,
) -> None:
    assert completed.returncode == 2, completed.stderr
    assert "Traceback" not in completed.stderr
    assert not completed.stdout
    assert "error: reliability-diagnostics:" in completed.stderr
    if expected_substring is not None:
        assert expected_substring in completed.stderr


@pytest.mark.parametrize("subcommand", ["status", "receipt"])
def test_reliability_diagnostics_rejects_malformed_and_directory_registry_without_traceback(
    tmp_path: Path,
    subcommand: str,
) -> None:
    malformed = tmp_path / "broken.json"
    malformed.write_text("{not json", encoding="utf-8")

    for bad_registry in (malformed, tmp_path):
        completed = _run_cli(
            [
                "--registry",
                str(bad_registry),
                "reliability-diagnostics",
                subcommand,
                "--goal-id",
                FIXTURE_GOAL_ID,
            ],
            cwd=tmp_path,
        )
        _assert_cli_error(completed)


def test_reliability_diagnostics_explicit_runtime_root_skips_broken_registry(
    tmp_path: Path,
) -> None:
    malformed = tmp_path / "broken.json"
    malformed.write_text("{not json", encoding="utf-8")
    runtime_root = tmp_path / "runtime"
    append_ledger_records(
        ledger_path(runtime_root, FIXTURE_GOAL_ID),
        run_dsh_fixture()["ledger_records"],
    )

    completed = _run_cli(
        [
            "--registry",
            str(malformed),
            "--runtime-root",
            str(runtime_root),
            "reliability-diagnostics",
            "status",
            "--goal-id",
            FIXTURE_GOAL_ID,
            "--with-receipt",
        ],
        cwd=tmp_path,
    )
    assert completed.returncode == 0, completed.stderr
    assert "Traceback" not in completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["ok"] is True
    assert payload["receipt"]["status"] == "degraded"


def test_reliability_diagnostics_relative_runtime_root_anchors_from_external_cwd(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    registry = project / ".loopx" / "registry.json"
    registry.parent.mkdir(parents=True)
    registry.write_text("{not json", encoding="utf-8")
    anchored_root = project / ".loopx-runtime"
    append_ledger_records(
        ledger_path(anchored_root, FIXTURE_GOAL_ID),
        run_dsh_fixture()["ledger_records"],
    )
    external_cwd = tmp_path / "elsewhere"
    external_cwd.mkdir()

    completed = _run_cli(
        [
            "--registry",
            str(registry),
            "--runtime-root",
            ".loopx-runtime",
            "reliability-diagnostics",
            "receipt",
            "--goal-id",
            FIXTURE_GOAL_ID,
        ],
        cwd=external_cwd,
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["ok"] is True
    assert payload["receipt"]["status"] == "degraded"
    assert not (external_cwd / ".loopx-runtime").exists()


def test_reliability_diagnostics_registry_common_runtime_root_anchors_from_external_cwd(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    registry = project / ".loopx" / "registry.json"
    registry.parent.mkdir(parents=True)
    registry.write_text(
        json.dumps({"common_runtime_root": ".project-runtime", "goals": []}),
        encoding="utf-8",
    )
    anchored_root = project / ".project-runtime"
    append_ledger_records(
        ledger_path(anchored_root, FIXTURE_GOAL_ID),
        run_dsh_fixture()["ledger_records"],
    )
    external_cwd = tmp_path / "elsewhere"
    external_cwd.mkdir()

    completed = _run_cli(
        [
            "--registry",
            str(registry),
            "reliability-diagnostics",
            "receipt",
            "--goal-id",
            FIXTURE_GOAL_ID,
        ],
        cwd=external_cwd,
    )
    assert completed.returncode == 0, completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["ok"] is True
    assert payload["receipt"]["status"] == "degraded"
    assert not (external_cwd / ".project-runtime").exists()


@pytest.mark.parametrize(
    ("cli_args", "expected_substring"),
    [
        (["--runtime-root", "", "reliability-diagnostics", "status", "--goal-id", FIXTURE_GOAL_ID], "--runtime-root"),
        (["--runtime-root", "   ", "reliability-diagnostics", "status", "--goal-id", FIXTURE_GOAL_ID], "--runtime-root"),
        (["--runtime-root", "", "reliability-diagnostics", "receipt", "--goal-id", FIXTURE_GOAL_ID], "--runtime-root"),
        (["reliability-diagnostics", "ingest", "--goal-id", FIXTURE_GOAL_ID, "--input", ""], "--input"),
        (["reliability-diagnostics", "ingest", "--goal-id", FIXTURE_GOAL_ID, "--input", "   "], "--input"),
    ],
)
def test_reliability_diagnostics_rejects_blank_runtime_root_and_input_fail_closed(
    tmp_path: Path,
    cli_args: list[str],
    expected_substring: str,
) -> None:
    runtime_root = tmp_path / "runtime"
    prefix = [] if "--runtime-root" in cli_args else ["--runtime-root", str(runtime_root)]
    completed = _run_cli([*prefix, *cli_args], cwd=tmp_path)
    _assert_cli_error(completed, expected_substring=expected_substring)


@pytest.mark.skipif(os.name == "nt", reason="POSIX ~user home lookup raises RuntimeError")
def test_reliability_diagnostics_handles_home_expansion_and_missing_user_fail_closed(
    tmp_path: Path,
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"goals": []}), encoding="utf-8")
    registry_bytes_before = registry.read_bytes()
    env = {**os.environ, "HOME": str(fake_home)}

    status_ok = _run_cli(
        [
            "--registry",
            str(registry),
            "--runtime-root",
            "~/runtime",
            "reliability-diagnostics",
            "status",
            "--goal-id",
            FIXTURE_GOAL_ID,
        ],
        cwd=tmp_path,
        env=env,
    )
    assert status_ok.returncode == 0, status_ok.stderr
    assert json.loads(status_ok.stdout)["ok"] is True

    bad_cases = [
        (["--registry", str(registry), "--runtime-root", "~loopx-missing-account/rt", "reliability-diagnostics", "status", "--goal-id", FIXTURE_GOAL_ID], "--runtime-root"),
        (["--registry", str(registry), "--runtime-root", "~/runtime", "reliability-diagnostics", "ingest", "--goal-id", FIXTURE_GOAL_ID, "--input", "~loopx-missing-account/in.ndjson"], "--input"),
    ]
    for cli_args, expected in bad_cases:
        completed = _run_cli(cli_args, cwd=tmp_path, env=env)
        _assert_cli_error(completed, expected_substring=expected)
    assert registry.read_bytes() == registry_bytes_before

    bad_registry = tmp_path / "bad_common_root_registry.json"
    bad_registry.write_text(
        json.dumps({"common_runtime_root": "~loopx-missing-account/rt", "goals": []}),
        encoding="utf-8",
    )
    bad_common = _run_cli(
        [
            "--registry",
            str(bad_registry),
            "reliability-diagnostics",
            "receipt",
            "--goal-id",
            FIXTURE_GOAL_ID,
        ],
        cwd=tmp_path,
        env=env,
    )
    _assert_cli_error(bad_common, expected_substring="common_runtime_root")
