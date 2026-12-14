"""CLI error-handling and runtime-root tests for `loopx goal-channel`."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from loopx.extensions.bundled import bundled_extension_manifest
from loopx.extensions.runtime import (
    default_extension_state_file,
    enable_extension,
    install_extension,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


def _run_cli(
    *args: str,
    cwd: Path,
) -> subprocess.CompletedProcess[str]:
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


def _assert_invalid_configuration(
    result: subprocess.CompletedProcess[str],
    *,
    operation: str,
    goal_id: str | None,
    private_root: Path,
) -> dict[str, object]:
    assert result.returncode == 1
    assert "Traceback" not in result.stderr
    assert "Traceback" not in result.stdout
    payload = json.loads(result.stdout)
    assert isinstance(payload, dict)
    assert payload["schema_version"] == "loopx_goal_channel_operation_v0"
    assert payload["ok"] is False
    assert payload["operation"] == operation
    assert payload["goal_id"] == goal_id
    assert payload["status"] == "blocked"
    assert payload["blocker"] == "invalid_configuration"
    assert payload["external_write_performed"] is False
    assert str(private_root) not in result.stdout
    return payload


def _make_invalid_registry(tmp_path: Path, kind: str) -> Path:
    registry = tmp_path / f"registry-{kind}"
    if kind == "malformed_json":
        registry.write_text("{broken", encoding="utf-8")
    elif kind == "non_object_json":
        registry.write_text("[]", encoding="utf-8")
    elif kind == "directory":
        registry.mkdir()
    else:
        registry.symlink_to(tmp_path / "missing-registry.json")
    return registry


def _enable_bundled_lark(runtime_root: Path) -> None:
    state_file = default_extension_state_file(runtime_root)
    install = install_extension(
        bundled_extension_manifest("loopx-lark"),
        state_file=state_file,
        operation="install",
        execute=True,
    )
    assert install["ok"] is True
    enable = enable_extension("loopx-lark", state_file=state_file, execute=True)
    assert enable["ok"] is True


@pytest.mark.parametrize(
    ("subargs", "operation", "goal_id"),
    [
        (["doctor", "--goal-id", "goal-1"], "doctor", "goal-1"),
        (["target", "list"], "target", None),
        (["runtime", "status", "--goal-id", "goal-1"], "runtime", "goal-1"),
        (
            ["configure", "--goal-id", "goal-1", "--no-auto-notify-human-gates"],
            "configure",
            "goal-1",
        ),
    ],
)
@pytest.mark.parametrize(
    "registry_kind",
    ["malformed_json", "non_object_json", "directory", "broken_symlink"],
)
def test_invalid_registry_returns_structured_invalid_configuration(
    tmp_path: Path,
    subargs: list[str],
    operation: str,
    goal_id: str | None,
    registry_kind: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    registry = _make_invalid_registry(tmp_path, registry_kind)

    result = _run_cli(
        "--format",
        "json",
        "--registry",
        str(registry),
        "goal-channel",
        *subargs,
        cwd=outside,
    )
    _assert_invalid_configuration(
        result,
        operation=operation,
        goal_id=goal_id,
        private_root=tmp_path,
    )
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("registry_kind", ["malformed_json", "directory", "broken_symlink"])
def test_target_list_with_explicit_runtime_root_skips_corrupt_registry(
    tmp_path: Path,
    registry_kind: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    _enable_bundled_lark(runtime_root)
    registry = _make_invalid_registry(tmp_path, registry_kind)

    result = _run_cli(
        "--format",
        "json",
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime_root),
        "goal-channel",
        "target",
        "list",
        cwd=outside,
    )
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert payload["details"] == {"target_count": 0, "items": []}
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize(
    ("subargs", "operation", "goal_id"),
    [
        (["doctor", "--goal-id", "goal-1"], "doctor", "goal-1"),
        (["target", "list"], "target", None),
    ],
)
@pytest.mark.parametrize("blank_runtime_root", ["", "   "])
def test_blank_runtime_root_fails_closed_as_invalid_configuration(
    tmp_path: Path,
    subargs: list[str],
    operation: str,
    goal_id: str | None,
    blank_runtime_root: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()

    result = _run_cli(
        "--format",
        "json",
        "--runtime-root",
        blank_runtime_root,
        "goal-channel",
        *subargs,
        cwd=outside,
    )
    _assert_invalid_configuration(
        result,
        operation=operation,
        goal_id=goal_id,
        private_root=tmp_path,
    )
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("bad_common_root", ["", "   ", 123])
def test_blank_or_non_string_common_runtime_root_fails_closed(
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
        "goal-channel",
        "doctor",
        "--goal-id",
        "goal-1",
        cwd=outside,
    )
    _assert_invalid_configuration(
        result,
        operation="doctor",
        goal_id="goal-1",
        private_root=tmp_path,
    )
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("blank_path", ["", "   "])
def test_blank_target_path_and_binding_path_fail_closed(
    tmp_path: Path,
    blank_path: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"goals": []}), encoding="utf-8")

    target_res = _run_cli(
        "--format",
        "json",
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime_root),
        "goal-channel",
        "target",
        "list",
        "--target-path",
        blank_path,
        cwd=outside,
    )
    _assert_invalid_configuration(
        target_res,
        operation="target",
        goal_id=None,
        private_root=tmp_path,
    )

    binding_res = _run_cli(
        "--format",
        "json",
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime_root),
        "goal-channel",
        "doctor",
        "--goal-id",
        "goal-1",
        "--binding-path",
        blank_path,
        cwd=outside,
    )
    _assert_invalid_configuration(
        binding_res,
        operation="doctor",
        goal_id="goal-1",
        private_root=tmp_path,
    )
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize(
    ("subargs", "operation"),
    [
        (["runtime", "status", "--goal-id", "goal-1"], "runtime"),
        (
            ["configure", "--goal-id", "goal-1", "--no-auto-notify-human-gates"],
            "configure",
        ),
    ],
)
def test_corrupt_source_registry_returns_structured_invalid_configuration(
    tmp_path: Path,
    subargs: list[str],
    operation: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    corrupt_source = tmp_path / "corrupt-source.json"
    corrupt_source.write_text("{broken", encoding="utf-8")
    global_registry = tmp_path / "registry.global.json"
    global_registry.write_text(
        json.dumps(
            {
                "goals": [
                    {
                        "id": "goal-1",
                        "status": "active",
                        "source_registry": str(corrupt_source),
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    result = _run_cli(
        "--format",
        "json",
        "--registry",
        str(global_registry),
        "goal-channel",
        *subargs,
        cwd=outside,
    )
    _assert_invalid_configuration(
        result,
        operation=operation,
        goal_id="goal-1",
        private_root=tmp_path,
    )
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("mode", ["common_runtime_root", "explicit_relative_flag"])
def test_target_list_anchors_relative_runtime_root_from_external_cwd(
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
    _enable_bundled_lark(anchored_runtime)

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
    cmd.extend(["goal-channel", "target", "list"])

    result = _run_cli(*cmd, cwd=outside)
    assert result.returncode == 0, result.stderr
    payload = json.loads(result.stdout)
    assert payload["ok"] is True
    assert payload["details"] == {"target_count": 0, "items": []}
    assert list(outside.iterdir()) == []


@pytest.mark.skipif(
    os.name == "nt", reason="POSIX ~user home lookup raises RuntimeError"
)
def test_missing_home_user_paths_return_structured_invalid_configuration(
    tmp_path: Path,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    registry = tmp_path / "registry.json"
    registry_bytes = json.dumps({"goals": []}).encode("utf-8")
    registry.write_bytes(registry_bytes)

    for cmd, operation, goal_id in (
        (
            [
                "--format",
                "json",
                "--registry",
                str(registry),
                "--runtime-root",
                "~loopx-missing-account/runtime",
                "goal-channel",
                "doctor",
                "--goal-id",
                "goal-1",
            ],
            "doctor",
            "goal-1",
        ),
        (
            [
                "--format",
                "json",
                "--registry",
                str(registry),
                "goal-channel",
                "target",
                "list",
                "--target-path",
                "~loopx-missing-account/targets.json",
            ],
            "target",
            None,
        ),
    ):
        result = _run_cli(*cmd, cwd=outside)
        _assert_invalid_configuration(
            result,
            operation=operation,
            goal_id=goal_id,
            private_root=tmp_path,
        )
    assert registry.read_bytes() == registry_bytes
    assert list(outside.iterdir()) == []
