"""CLI validation and runtime-root resolution tests for `loopx configuration-backup`."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]


def _run_cli(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "loopx.cli", *args],
        cwd=cwd,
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


def _assert_cli_failure(
    result: subprocess.CompletedProcess[str],
    *,
    error_substring: str | None = None,
) -> dict[str, object]:
    assert result.returncode == 1
    assert "Traceback" not in result.stderr
    assert "Traceback" not in result.stdout
    payload = json.loads(result.stdout)
    assert isinstance(payload, dict)
    assert payload["ok"] is False
    assert payload["activation_performed"] is False
    if error_substring is not None:
        assert error_substring in str(payload.get("error") or "")
    return payload


def _create_valid_bundle(tmp_path: Path) -> tuple[Path, str]:
    outside = tmp_path / "setup-cwd"
    outside.mkdir(exist_ok=True)
    runtime_root = tmp_path / "setup-runtime"
    runtime_root.mkdir(exist_ok=True)
    registry = tmp_path / "setup-registry.json"
    registry.write_text(json.dumps({"goals": []}), encoding="utf-8")
    bundle = tmp_path / "valid-backup.json"
    result = _run_cli(
        "--format",
        "json",
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime_root),
        "configuration-backup",
        "export",
        "--output",
        str(bundle),
        "--execute",
        cwd=outside,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert payload["written"] is True
    return bundle, str(payload["sha256"])


@pytest.mark.parametrize("execute", [False, True])
@pytest.mark.parametrize("blank_output", ["", "   "])
def test_export_blank_output_fails_closed_without_writing_files(
    tmp_path: Path,
    execute: bool,
    blank_output: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"goals": []}), encoding="utf-8")

    cmd = [
        "--format",
        "json",
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime_root),
        "configuration-backup",
        "export",
        "--output",
        blank_output,
    ]
    if execute:
        cmd.append("--execute")

    result = _run_cli(*cmd, cwd=outside)
    _assert_cli_failure(result, error_substring="--output must be a non-empty path")
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("blank_runtime_root", ["", "   "])
def test_export_blank_runtime_root_fails_closed(
    tmp_path: Path,
    blank_runtime_root: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"goals": []}), encoding="utf-8")

    result = _run_cli(
        "--format",
        "json",
        "--registry",
        str(registry),
        "--runtime-root",
        blank_runtime_root,
        "configuration-backup",
        "export",
        "--output",
        str(tmp_path / "out.json"),
        cwd=outside,
    )
    _assert_cli_failure(
        result, error_substring="--runtime-root must be a non-empty path"
    )
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("blank_goal_id", ["", "   "])
def test_export_blank_goal_id_fails_closed(
    tmp_path: Path,
    blank_goal_id: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"goals": []}), encoding="utf-8")

    result = _run_cli(
        "--format",
        "json",
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime_root),
        "configuration-backup",
        "export",
        "--goal-id",
        blank_goal_id,
        "--output",
        str(tmp_path / "out.json"),
        cwd=outside,
    )
    _assert_cli_failure(result, error_substring="--goal-id must be non-empty")
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize(
    "registry_kind",
    ["malformed_json", "non_object_json", "directory", "broken_symlink"],
)
def test_export_invalid_registry_fails_closed(
    tmp_path: Path,
    registry_kind: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    registry = tmp_path / f"registry-{registry_kind}"
    if registry_kind == "malformed_json":
        registry.write_text("{broken", encoding="utf-8")
    elif registry_kind == "non_object_json":
        registry.write_text("[]", encoding="utf-8")
    elif registry_kind == "directory":
        registry.mkdir()
    else:
        registry.symlink_to(tmp_path / "missing-registry.json")

    result = _run_cli(
        "--format",
        "json",
        "--registry",
        str(registry),
        "configuration-backup",
        "export",
        "--output",
        str(tmp_path / "out.json"),
        cwd=outside,
    )
    _assert_cli_failure(result)
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("bad_common_root", ["", "   ", 123])
def test_export_blank_or_non_string_common_runtime_root_fails_closed(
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
        "configuration-backup",
        "export",
        "--output",
        str(tmp_path / "out.json"),
        cwd=outside,
    )
    _assert_cli_failure(
        result, error_substring="common_runtime_root must be a non-empty path"
    )
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("mode", ["common_runtime_root", "explicit_relative_flag"])
def test_export_anchors_relative_runtime_root_from_external_cwd(
    tmp_path: Path,
    mode: str,
) -> None:
    project = tmp_path / "project"
    registry = project / ".loopx" / "registry.json"
    registry.parent.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()

    relative_root = ".loopx/custom-runtime"
    anchored_runtime = project / relative_root
    anchored_runtime.mkdir(parents=True)
    machine_config = anchored_runtime / "machine" / "configuration.json"
    machine_config.parent.mkdir(parents=True, exist_ok=True)
    machine_config.write_text(
        json.dumps(
            {
                "schema_version": "loopx_machine_configuration_v0",
                "namespaces": {
                    "goal_storage": {
                        "schema_version": "loopx_goal_storage_defaults_v0",
                        "new_goal_provider": "sqlite",
                    }
                },
            }
        ),
        encoding="utf-8",
    )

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

    cmd = ["--format", "json", "--registry", str(registry)]
    if mode == "explicit_relative_flag":
        cmd.extend(["--runtime-root", relative_root])
    cmd.extend(["configuration-backup", "export", "--output", str(tmp_path / "out.json")])

    result = _run_cli(*cmd, cwd=outside)
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert payload["machine_configuration_present"] is True
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("execute", [False, True])
@pytest.mark.parametrize("blank_destination", ["", "   "])
def test_restore_blank_destination_fails_closed(
    tmp_path: Path,
    execute: bool,
    blank_destination: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    bundle, sha = _create_valid_bundle(tmp_path)

    cmd = [
        "--format",
        "json",
        "configuration-backup",
        "restore",
        "--input",
        str(bundle),
        "--destination",
        blank_destination,
        "--expected-sha256",
        sha,
    ]
    if execute:
        cmd.append("--execute")

    result = _run_cli(*cmd, cwd=outside)
    _assert_cli_failure(
        result, error_substring="--destination must be a non-empty path"
    )
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("blank_sha", ["", "   "])
def test_restore_blank_expected_sha256_fails_closed(
    tmp_path: Path,
    blank_sha: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    bundle, _ = _create_valid_bundle(tmp_path)

    result = _run_cli(
        "--format",
        "json",
        "configuration-backup",
        "restore",
        "--input",
        str(bundle),
        "--destination",
        str(tmp_path / "restored"),
        "--expected-sha256",
        blank_sha,
        cwd=outside,
    )
    _assert_cli_failure(result, error_substring="--expected-sha256 must not be empty")
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("blank_path", ["", "   "])
def test_verify_and_compare_blank_paths_fail_closed(
    tmp_path: Path,
    blank_path: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    bundle, _ = _create_valid_bundle(tmp_path)

    verify_res = _run_cli(
        "--format",
        "json",
        "configuration-backup",
        "verify",
        "--input",
        blank_path,
        cwd=outside,
    )
    _assert_cli_failure(
        verify_res, error_substring="--input must be a non-empty path"
    )

    compare_before_res = _run_cli(
        "--format",
        "json",
        "configuration-backup",
        "compare",
        "--before",
        blank_path,
        "--after",
        str(bundle),
        cwd=outside,
    )
    _assert_cli_failure(
        compare_before_res, error_substring="--before must be a non-empty path"
    )

    compare_after_res = _run_cli(
        "--format",
        "json",
        "configuration-backup",
        "compare",
        "--before",
        str(bundle),
        "--after",
        blank_path,
        cwd=outside,
    )
    _assert_cli_failure(
        compare_after_res, error_substring="--after must be a non-empty path"
    )
    assert list(outside.iterdir()) == []


def test_verify_and_compare_succeed_even_with_corrupt_registry_flag(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    bundle, _ = _create_valid_bundle(tmp_path)
    corrupt_registry = tmp_path / "corrupt-registry.json"
    corrupt_registry.write_text("{broken", encoding="utf-8")

    verify_res = _run_cli(
        "--format",
        "json",
        "--registry",
        str(corrupt_registry),
        "configuration-backup",
        "verify",
        "--input",
        str(bundle),
        cwd=outside,
    )
    assert verify_res.returncode == 0, verify_res.stderr
    assert json.loads(verify_res.stdout)["ok"] is True

    compare_res = _run_cli(
        "--format",
        "json",
        "--registry",
        str(corrupt_registry),
        "configuration-backup",
        "compare",
        "--before",
        str(bundle),
        "--after",
        str(bundle),
        cwd=outside,
    )
    assert compare_res.returncode == 0, compare_res.stderr
    assert json.loads(compare_res.stdout)["ok"] is True
    assert list(outside.iterdir()) == []


@pytest.mark.skipif(os.name != "posix", reason="POSIX ~user expansion behavior")
def test_configuration_backup_rejects_unresolvable_tilde_user_and_broken_parent_links(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    registry = tmp_path / "registry.json"
    registry.write_text('{"schema_version": "loopx_registry_v0", "goals": []}\n', encoding="utf-8")
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    broken_link = tmp_path / "broken-parent"
    broken_link.symlink_to(tmp_path / "missing-target")
    regular_file = tmp_path / "regular-parent"
    regular_file.write_text("file\n", encoding="utf-8")
    valid_target = tmp_path / "valid-target"
    valid_target.mkdir()
    valid_link = tmp_path / "valid-parent"
    valid_link.symlink_to(valid_target)

    # Unknown ~user home expansion fails closed without raw traceback.
    proc_tilde = _run_cli(
        "--format",
        "json",
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime_root),
        "configuration-backup",
        "export",
        "--output",
        "~loopx-missing-account/out.json",
        cwd=outside,
    )
    assert proc_tilde.returncode == 1
    assert "Traceback" not in proc_tilde.stderr
    payload_tilde = json.loads(proc_tilde.stdout)
    assert payload_tilde["ok"] is False
    assert "--output" in payload_tilde["error"]
    assert "home directory" in payload_tilde["error"]

    # Broken symlink parent and regular-file parent reject --output and --runtime-root.
    for parent, fragment in ((broken_link, "broken symbolic link"), (regular_file, "regular file")):
        proc_out = _run_cli(
            "--format",
            "json",
            "--registry",
            str(registry),
            "--runtime-root",
            str(runtime_root),
            "configuration-backup",
            "export",
            "--output",
            str(parent / "backup.json"),
            cwd=outside,
        )
        assert proc_out.returncode == 1
        payload_out = json.loads(proc_out.stdout)
        assert payload_out["ok"] is False
        assert "--output" in payload_out["error"]
        assert fragment in payload_out["error"]

        proc_rt = _run_cli(
            "--format",
            "json",
            "--registry",
            str(registry),
            "--runtime-root",
            str(parent / "rt"),
            "configuration-backup",
            "export",
            "--output",
            str(tmp_path / "ok.json"),
            cwd=outside,
        )
        assert proc_rt.returncode == 1
        payload_rt = json.loads(proc_rt.stdout)
        assert payload_rt["ok"] is False
        assert "--runtime-root" in payload_rt["error"]
        assert fragment in payload_rt["error"]

    # Valid symlink parent remains accepted for preview export.
    proc_ok = _run_cli(
        "--format",
        "json",
        "--registry",
        str(registry),
        "--runtime-root",
        str(valid_link / "rt"),
        "configuration-backup",
        "export",
        "--output",
        str(valid_link / "sub" / "backup.json"),
        cwd=outside,
    )
    assert proc_ok.returncode == 0
    assert json.loads(proc_ok.stdout)["ok"] is True
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("rel_path", ["missing/../broken", "missing/../broken/backup.json"])
def test_configuration_backup_rejects_broken_link_via_missing_dotdot(
    tmp_path: Path,
    rel_path: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    absent = outside / "absent"
    (outside / "broken").symlink_to(absent)
    registry = tmp_path / "registry.json"
    registry.write_text('{"schema_version": "loopx_registry_v0", "goals": []}\n', encoding="utf-8")
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()

    proc = _run_cli(
        "--format",
        "json",
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime_root),
        "configuration-backup",
        "export",
        "--output",
        rel_path,
        cwd=outside,
    )
    assert proc.returncode == 1
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert "--output" in payload["error"]
    assert "broken symbolic link" in payload["error"]
    assert not absent.exists()
