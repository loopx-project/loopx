from __future__ import annotations

import argparse
from collections.abc import Iterator
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from loopx.cli_commands import authority_archive as archive_cli
from tests.control_plane.canonical_authority_fixture import (
    initialize_canonical_authority,
    managed_module_sqlite_runtime,
)


@pytest.fixture(autouse=True, scope="module")
def _module_sqlite_runtime(tmp_path_factory: pytest.TempPathFactory) -> Iterator[None]:
    with managed_module_sqlite_runtime(tmp_path_factory, prefix="authority-archive-cli-"):
        yield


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


def _assert_failed_no_change(
    completed: subprocess.CompletedProcess[str],
    *,
    expected_substring: str,
) -> dict[str, object]:
    assert completed.returncode == 1, completed.stderr
    assert "Traceback" not in completed.stderr
    payload = json.loads(completed.stdout)
    assert isinstance(payload, dict)
    assert payload["status"] == "failed"
    assert payload["authority_changed"] is False
    assert payload.get("reason_code") != "migration_outcome_unknown"
    assert "requires_same_plan_retry" not in payload
    assert expected_substring in str(payload["reason"])
    return payload


@pytest.mark.parametrize(
    ("cli_args", "expected_substring"),
    [
        (["authority-archive", "inspect", "--source", ""], "--source"),
        (["authority-archive", "inspect", "--source", "   "], "--source"),
        (["authority-archive", "verify", "--archive", ""], "--archive"),
        (["authority-archive", "verify", "--archive", "   "], "--archive"),
        (["--runtime-root", "", "authority-archive", "export", "--goal-id", "g1", "--archive", "a.ndjson"], "--runtime-root"),
        (["--runtime-root", "   ", "authority-archive", "export", "--goal-id", "g1", "--archive", "a.ndjson"], "--runtime-root"),
        (["--runtime-root", "", "authority-archive", "upgrade"], "--runtime-root"),
        (["--runtime-root", "   ", "authority-archive", "upgrade"], "--runtime-root"),
        (["authority-archive", "export", "--goal-id", "   ", "--archive", "a.ndjson"], "goal id"),
        (["authority-archive", "export", "--goal-id", "../escape", "--archive", "a.ndjson"], "goal id"),
        (["authority-archive", "restore", "--goal-id", "g1", "--archive", "a.ndjson", "--destination", "", "--provider", "file", "--archive-sha256", "a" * 64], "--destination"),
        (["authority-archive", "restore", "--goal-id", "g1", "--archive", "a.ndjson", "--destination", "dest", "--provider", "file", "--archive-sha256", "   "], "--archive-sha256"),
        (["authority-archive", "restore-receipt", "--goal-id", "g1", "--destination", "   ", "--provider", "file", "--archive-sha256", "a" * 64], "--destination"),
        (["authority-archive", "audit", "--goal-id", "g1", "--archive", "a.ndjson", "--archive-sha256", "a" * 64, "--destination", ""], "--destination"),
        (["authority-archive", "plan-migration", "--goal-id", "g1", "--plan", "", "--provider", "sqlite"], "--plan"),
        (["authority-archive", "migrate", "--goal-id", "g1", "--plan", "   ", "--plan-sha256", "a" * 64, "--execute"], "--plan"),
        (["authority-archive", "migrate", "--goal-id", "g1", "--plan", "p.json", "--plan-sha256", "   ", "--execute"], "--plan-sha256"),
        (["authority-archive", "migrate", "--goal-id", "../escape", "--plan", "p.json", "--plan-sha256", "a" * 64, "--execute"], "goal id"),
    ],
)
def test_authority_archive_rejects_blank_and_invalid_inputs_before_dispatch(
    tmp_path: Path,
    cli_args: list[str],
    expected_substring: str,
) -> None:
    runtime_root = tmp_path / "runtime"
    prefix = [] if "--runtime-root" in cli_args else ["--runtime-root", str(runtime_root)]
    completed = _run_cli([*prefix, *cli_args], cwd=tmp_path)
    _assert_failed_no_change(completed, expected_substring=expected_substring)


def test_migrate_execute_pre_dispatch_registry_error_does_not_claim_outcome_unknown(
    tmp_path: Path,
) -> None:
    bad_registry = tmp_path / "broken.json"
    bad_registry.write_text("{not json", encoding="utf-8")

    completed = _run_cli(
        [
            "--registry",
            str(bad_registry),
            "authority-archive",
            "migrate",
            "--goal-id",
            "g1",
            "--plan",
            str(tmp_path / "plan.json"),
            "--plan-sha256",
            "a" * 64,
            "--execute",
        ],
        cwd=tmp_path,
    )
    _assert_failed_no_change(completed, expected_substring="Expecting property name")


def test_migrate_execute_post_dispatch_error_preserves_outcome_unknown(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _boom(*_args: object, **_kwargs: object) -> dict[str, object]:
        raise RuntimeError("transport disconnected after dispatch")

    monkeypatch.setattr(archive_cli, "effect_runtime_result", _boom)
    emitted: list[dict[str, object]] = []
    args = argparse.Namespace(
        command="authority-archive",
        authority_archive_action="migrate",
        goal_id="g1",
        plan=str(tmp_path / "plan.json"),
        plan_sha256="a" * 64,
        execute=True,
    )
    code = archive_cli.handle_authority_archive_command(
        args,
        registry_path=tmp_path / "registry.json",
        runtime_root_arg=str(tmp_path / "runtime"),
        print_payload=lambda payload, _fmt, _render: emitted.append(payload),
        output_format=lambda _args: "json",
    )
    assert code == 1
    assert len(emitted) == 1
    assert emitted[0]["status"] == "failed"
    assert emitted[0]["authority_changed"] is None
    assert emitted[0]["reason_code"] == "migration_outcome_unknown"
    assert emitted[0]["requires_same_plan_retry"] is True


def test_export_explicit_runtime_root_skips_broken_registry_and_anchors_relative_path(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    registry = project / ".loopx" / "registry.json"
    registry.parent.mkdir(parents=True)
    registry.write_text("{broken json", encoding="utf-8")

    runtime = project / ".loopx-runtime"
    state = project / "state.md"
    state.write_text("# Synthetic canonical state\n", encoding="utf-8")
    initialize_canonical_authority(
        runtime,
        "archive-anchor-goal",
        {"goal_id": "archive-anchor-goal", "items": []},
        state_path=state,
        provider="file",
    )

    external_cwd = tmp_path / "elsewhere"
    external_cwd.mkdir()
    archive_file = tmp_path / "out.ndjson"

    completed = _run_cli(
        [
            "--registry",
            str(registry),
            "--runtime-root",
            ".loopx-runtime",
            "authority-archive",
            "export",
            "--goal-id",
            "archive-anchor-goal",
            "--archive",
            str(archive_file),
        ],
        cwd=external_cwd,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    payload = json.loads(completed.stdout)
    assert payload["status"] == "exported"
    assert payload["authority_changed"] is False
    assert archive_file.is_file()
    assert not (external_cwd / ".loopx-runtime").exists()


@pytest.mark.parametrize("bad_declared", ["   ", 123, ["x"]])
def test_authority_archive_rejects_invalid_common_runtime_root(
    tmp_path: Path,
    bad_declared: object,
) -> None:
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps({"common_runtime_root": bad_declared, "goals": []}),
        encoding="utf-8",
    )
    completed = _run_cli(
        [
            "--registry",
            str(registry),
            "authority-archive",
            "export",
            "--goal-id",
            "g1",
            "--archive",
            str(tmp_path / "a.ndjson"),
        ],
        cwd=tmp_path,
    )
    _assert_failed_no_change(completed, expected_substring="common_runtime_root")


@pytest.mark.skipif(os.name == "nt", reason="POSIX ~user home lookup raises RuntimeError")
def test_authority_archive_handles_home_expansion_and_missing_user_fail_closed(
    tmp_path: Path,
) -> None:
    fake_home = tmp_path / "home"
    runtime = fake_home / "runtime"
    state = tmp_path / "state.md"
    state.write_text("# Synthetic canonical state\n", encoding="utf-8")
    initialize_canonical_authority(
        runtime,
        "home-expand-goal",
        {"goal_id": "home-expand-goal", "items": []},
        state_path=state,
        provider="file",
    )
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"goals": []}), encoding="utf-8")
    registry_bytes_before = registry.read_bytes()
    env = {**os.environ, "HOME": str(fake_home)}

    exported = _run_cli(
        [
            "--registry",
            str(registry),
            "--runtime-root",
            "~/runtime",
            "authority-archive",
            "export",
            "--goal-id",
            "home-expand-goal",
            "--archive",
            "~/exported.ndjson",
        ],
        cwd=tmp_path,
        env=env,
    )
    assert exported.returncode == 0, exported.stdout + exported.stderr
    assert json.loads(exported.stdout)["status"] == "exported"
    assert (fake_home / "exported.ndjson").is_file()

    bad_cases = [
        (["--registry", str(registry), "--runtime-root", "~loopx-missing-account/rt", "authority-archive", "export", "--goal-id", "g1", "--archive", str(tmp_path / "x.ndjson")], "--runtime-root"),
        (["--registry", str(registry), "authority-archive", "inspect", "--source", "~loopx-missing-account/src"], "--source"),
        (["--registry", str(registry), "authority-archive", "verify", "--archive", "~loopx-missing-account/a.ndjson"], "--archive"),
        (["--registry", str(registry), "authority-archive", "restore-receipt", "--goal-id", "g1", "--destination", "~loopx-missing-account/dest", "--provider", "file", "--archive-sha256", "a" * 64], "--destination"),
        (["--registry", str(registry), "--runtime-root", "~/runtime", "authority-archive", "migrate", "--goal-id", "g1", "--plan", "~loopx-missing-account/plan.json", "--plan-sha256", "a" * 64, "--execute"], "--plan"),
    ]
    for cli_args, expected in bad_cases:
        completed = _run_cli(cli_args, cwd=tmp_path, env=env)
        _assert_failed_no_change(completed, expected_substring=expected)
    assert registry.read_bytes() == registry_bytes_before

    bad_registry = tmp_path / "bad_common_root.json"
    bad_registry.write_text(
        json.dumps({"common_runtime_root": "~loopx-missing-account/rt", "goals": []}),
        encoding="utf-8",
    )
    bad_common = _run_cli(
        [
            "--registry",
            str(bad_registry),
            "authority-archive",
            "export",
            "--goal-id",
            "g1",
            "--archive",
            str(tmp_path / "y.ndjson"),
        ],
        cwd=tmp_path,
        env=env,
    )
    _assert_failed_no_change(bad_common, expected_substring="common_runtime_root")

    # Dangling parent symlink and regular-file parent ancestor fail closed before dispatch.
    broken_link = tmp_path / "broken-parent"
    broken_link.symlink_to(tmp_path / "missing-target")
    regular_file = tmp_path / "not-a-dir.txt"
    regular_file.write_text("x", encoding="utf-8")

    for cli_args, expected in (
        (["--registry", str(registry), "--runtime-root", str(broken_link / "rt"), "authority-archive", "export", "--goal-id", "home-expand-goal", "--archive", str(tmp_path / "out1.ndjson")], "--runtime-root"),
        (["--registry", str(registry), "--runtime-root", str(regular_file / "rt"), "authority-archive", "export", "--goal-id", "home-expand-goal", "--archive", str(tmp_path / "out2.ndjson")], "--runtime-root"),
        (["--registry", str(registry), "--runtime-root", str(runtime), "authority-archive", "export", "--goal-id", "home-expand-goal", "--archive", str(broken_link / "out3.ndjson")], "--archive"),
        (["--registry", str(registry), "--runtime-root", str(runtime), "authority-archive", "migrate", "--goal-id", "home-expand-goal", "--plan", str(broken_link / "plan.json"), "--plan-sha256", "a" * 64, "--execute"], "--plan"),
    ):
        completed = _run_cli(cli_args, cwd=tmp_path, env=env)
        _assert_failed_no_change(completed, expected_substring=expected)

    # Positive contrast: valid symlink parent directory still exports cleanly.
    valid_parent = tmp_path / "valid-parent"
    valid_parent.symlink_to(fake_home)
    via_link = _run_cli(
        [
            "--registry",
            str(registry),
            "--runtime-root",
            str(valid_parent / "runtime"),
            "authority-archive",
            "export",
            "--goal-id",
            "home-expand-goal",
            "--archive",
            str(valid_parent / "exported-via-link.ndjson"),
        ],
        cwd=tmp_path,
        env=env,
    )
    assert via_link.returncode == 0, via_link.stdout + via_link.stderr
    assert json.loads(via_link.stdout)["status"] == "exported"
