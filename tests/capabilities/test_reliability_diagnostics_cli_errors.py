"""CLI error-handling and runtime-root resolution tests for reliability-diagnostics."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from loopx.capabilities.reliability_diagnostics import (
    FIXTURE_GOAL_ID,
    ledger_path,
    run_dsh_fixture,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _run_cli(
    *args: str,
    cwd: Path,
    stdin_text: str | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "loopx.cli", *args],
        cwd=cwd,
        input=stdin_text,
        env={
            **os.environ,
            "PYTHONPATH": str(REPO_ROOT),
            "LOOPX_USAGE_PING": "0",
        },
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
    )


def _assert_cli_error(result: subprocess.CompletedProcess[str]) -> None:
    assert result.returncode == 2
    assert not result.stdout
    assert "Traceback" not in result.stderr
    assert result.stderr.startswith("error: reliability-diagnostics: ")


def _fixture_ndjson() -> str:
    return (
        "\n".join(json.dumps(row) for row in run_dsh_fixture()["ledger_records"])
        + "\n"
    )


@pytest.mark.parametrize("subcommand", ["status", "receipt", "ingest"])
@pytest.mark.parametrize(
    "registry_kind",
    ["malformed_json", "non_object_json", "directory", "broken_symlink"],
)
def test_invalid_registry_fails_closed_without_traceback(
    tmp_path: Path,
    subcommand: str,
    registry_kind: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    registry = tmp_path / "registry"
    if registry_kind == "malformed_json":
        registry.write_text("{broken", encoding="utf-8")
    elif registry_kind == "non_object_json":
        registry.write_text("[]", encoding="utf-8")
    elif registry_kind == "directory":
        registry.mkdir()
    else:
        registry.symlink_to(tmp_path / "missing-target.json")

    cmd = [
        "--format",
        "json",
        "--registry",
        str(registry),
        "reliability-diagnostics",
        subcommand,
        "--goal-id",
        FIXTURE_GOAL_ID,
    ]
    if subcommand == "ingest":
        cmd.extend(["--input", "-"])

    result = _run_cli(*cmd, cwd=outside, stdin_text=_fixture_ndjson())
    _assert_cli_error(result)
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("registry_kind", ["malformed_json", "directory", "broken_symlink"])
def test_explicit_runtime_root_skips_corrupt_registry(
    tmp_path: Path,
    registry_kind: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    registry = tmp_path / "registry"
    if registry_kind == "malformed_json":
        registry.write_text("{broken", encoding="utf-8")
    elif registry_kind == "directory":
        registry.mkdir()
    else:
        registry.symlink_to(tmp_path / "missing-target.json")

    ingest = _run_cli(
        "--format",
        "json",
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime_root),
        "reliability-diagnostics",
        "ingest",
        "--goal-id",
        FIXTURE_GOAL_ID,
        "--input",
        "-",
        cwd=outside,
        stdin_text=_fixture_ndjson(),
    )
    assert ingest.returncode == 0, ingest.stderr
    assert json.loads(ingest.stdout)["ok"] is True

    status = _run_cli(
        "--format",
        "json",
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime_root),
        "reliability-diagnostics",
        "status",
        "--goal-id",
        FIXTURE_GOAL_ID,
        "--with-receipt",
        cwd=outside,
    )
    assert status.returncode == 0, status.stderr
    payload = json.loads(status.stdout)
    assert payload["ok"] is True
    assert payload["receipt"]["status"] == "degraded"
    assert ledger_path(runtime_root, FIXTURE_GOAL_ID).is_file()
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("subcommand", ["status", "receipt", "ingest"])
@pytest.mark.parametrize("blank_runtime_root", ["", "   "])
def test_blank_runtime_root_fails_closed_without_creating_directories(
    tmp_path: Path,
    subcommand: str,
    blank_runtime_root: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    cmd = [
        "--format",
        "json",
        "--runtime-root",
        blank_runtime_root,
        "reliability-diagnostics",
        subcommand,
        "--goal-id",
        FIXTURE_GOAL_ID,
    ]
    if subcommand == "ingest":
        cmd.extend(["--input", "-"])

    result = _run_cli(*cmd, cwd=outside, stdin_text=_fixture_ndjson())
    _assert_cli_error(result)
    assert "--runtime-root must be a non-empty path" in result.stderr
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("bad_common_root", ["", "   ", 123])
def test_blank_or_non_string_registry_common_runtime_root_fails_closed(
    tmp_path: Path,
    bad_common_root: object,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps({"common_runtime_root": bad_common_root, "goals": []}),
        encoding="utf-8",
    )

    result = _run_cli(
        "--format",
        "json",
        "--registry",
        str(registry),
        "reliability-diagnostics",
        "status",
        "--goal-id",
        FIXTURE_GOAL_ID,
        cwd=outside,
    )
    _assert_cli_error(result)
    assert "common_runtime_root must be a non-empty path" in result.stderr
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("blank_input", ["", "   "])
def test_ingest_blank_input_fails_closed_without_writing_ledger(
    tmp_path: Path,
    blank_input: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()

    result = _run_cli(
        "--format",
        "json",
        "--runtime-root",
        str(runtime_root),
        "reliability-diagnostics",
        "ingest",
        "--goal-id",
        FIXTURE_GOAL_ID,
        "--input",
        blank_input,
        cwd=outside,
    )
    _assert_cli_error(result)
    assert "--input must be a non-empty file path or '-'" in result.stderr
    assert not ledger_path(runtime_root, FIXTURE_GOAL_ID).exists()
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("mode", ["common_runtime_root", "explicit_relative_flag"])
def test_relative_runtime_root_anchors_to_registry_project_root_from_external_cwd(
    tmp_path: Path,
    mode: str,
) -> None:
    project = tmp_path / "project"
    registry = project / ".loopx" / "registry.json"
    registry.parent.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()

    relative_root = ".loopx/custom-runtime"
    registry.write_text(
        json.dumps(
            {
                "goals": [],
                **(
                    {"common_runtime_root": relative_root}
                    if mode == "common_runtime_root"
                    else {}
                ),
            }
        ),
        encoding="utf-8",
    )

    common_flags = ["--format", "json", "--registry", str(registry)]
    if mode == "explicit_relative_flag":
        common_flags.extend(["--runtime-root", relative_root])

    ingest = _run_cli(
        *common_flags,
        "reliability-diagnostics",
        "ingest",
        "--goal-id",
        FIXTURE_GOAL_ID,
        "--input",
        "-",
        cwd=outside,
        stdin_text=_fixture_ndjson(),
    )
    assert ingest.returncode == 0, ingest.stderr
    assert json.loads(ingest.stdout)["ok"] is True

    receipt = _run_cli(
        *common_flags,
        "reliability-diagnostics",
        "receipt",
        "--goal-id",
        FIXTURE_GOAL_ID,
        cwd=outside,
    )
    assert receipt.returncode == 0, receipt.stderr
    assert json.loads(receipt.stdout)["receipt"]["status"] == "degraded"

    expected_runtime = project / relative_root
    assert ledger_path(expected_runtime, FIXTURE_GOAL_ID).is_file()
    assert list(outside.iterdir()) == []
