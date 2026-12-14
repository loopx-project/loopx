from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

import pytest
from test_local_delegation import service as delegation_service

from loopx.cli_commands import delegation

service = delegation_service


def _run_cli(
    *args: str,
    cwd: Path,
    env: dict[str, str] | None = None,
) -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
    merged_env = dict(os.environ)
    if env:
        merged_env.update(env)
    proc = subprocess.run(
        [sys.executable, "-m", "loopx.cli", *args],
        cwd=cwd,
        env=merged_env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert "Traceback" not in proc.stdout
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert isinstance(payload, dict)
    return proc, payload


@pytest.mark.parametrize(
    ("extra_args", "expected_fragment"),
    [
        (["--operation-id", ""], "does not select an operation"),
        (["--binding-id", ""], "binding is only supplied on start/inspect"),
        (["--brief-file", ""], "brief and parent request are only supplied on start"),
        (["--parent-request-id", ""], "brief and parent request are only supplied on start"),
        (["--consumer-operation-id", ""], "--consumer-operation-id is required only for adopt"),
    ],
)
def test_list_rejects_empty_action_mismatched_flags(
    tmp_path: Path,
    extra_args: list[str],
    expected_fragment: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    registry = tmp_path / "registry.json"
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    config = tmp_path / "bindings.json"
    config.write_text("{}", encoding="utf-8")

    proc, payload = _run_cli(
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime_root),
        "delegation",
        "list",
        "--goal-id",
        "goal-a",
        "--agent-id",
        "lead",
        "--execution-config",
        str(config),
        *extra_args,
        cwd=outside,
    )

    assert proc.returncode == 1
    assert payload["ok"] is False
    assert expected_fragment in payload["error"]
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize(
    ("action_args", "expected_fragment"),
    [
        (["list", "--goal-id", "", "--agent-id", "lead"], "--goal-id"),
        (["list", "--goal-id", "   ", "--agent-id", "lead"], "--goal-id"),
        (["list", "--goal-id", "goal-a", "--agent-id", ""], "--agent-id"),
        (["list", "--goal-id", "goal-a", "--agent-id", "   "], "--agent-id"),
        (["read", "--goal-id", "goal-a", "--agent-id", "lead", "--operation-id", ""], "--operation-id"),
        (["read", "--goal-id", "goal-a", "--agent-id", "lead", "--operation-id", "   "], "--operation-id"),
        (["inspect", "--goal-id", "goal-a", "--agent-id", "lead", "--binding-id", ""], "--binding-id"),
        (["inspect", "--goal-id", "goal-a", "--agent-id", "lead", "--binding-id", "   "], "--binding-id"),
        (["operations", "--goal-id", "goal-a", "--agent-id", "lead", "--cursor", ""], "--cursor"),
        (["operations", "--goal-id", "goal-a", "--agent-id", "lead", "--cursor", "   "], "--cursor"),
        (
            [
                "adopt",
                "--execute",
                "--goal-id",
                "goal-a",
                "--agent-id",
                "lead",
                "--operation-id",
                "op-1",
                "--consumer-operation-id",
                "",
            ],
            "--consumer-operation-id",
        ),
        (
            [
                "adopt",
                "--execute",
                "--goal-id",
                "goal-a",
                "--agent-id",
                "lead",
                "--operation-id",
                "op-1",
                "--consumer-operation-id",
                "   ",
            ],
            "--consumer-operation-id",
        ),
        (
            [
                "start",
                "--execute",
                "--goal-id",
                "goal-a",
                "--agent-id",
                "lead",
                "--operation-id",
                "op-1",
                "--binding-id",
                "   ",
                "--brief-file",
                "brief.json",
            ],
            "--binding-id",
        ),
        (
            [
                "start",
                "--execute",
                "--goal-id",
                "goal-a",
                "--agent-id",
                "lead",
                "--operation-id",
                "op-1",
                "--binding-id",
                "analysis",
                "--brief-file",
                "",
            ],
            "--brief-file",
        ),
        (
            [
                "start",
                "--execute",
                "--goal-id",
                "goal-a",
                "--agent-id",
                "lead",
                "--operation-id",
                "op-1",
                "--binding-id",
                "analysis",
                "--brief-file",
                "   ",
            ],
            "--brief-file",
        ),
        (
            [
                "start",
                "--execute",
                "--goal-id",
                "goal-a",
                "--agent-id",
                "lead",
                "--operation-id",
                "op-1",
                "--binding-id",
                "analysis",
                "--brief-file",
                "brief.json",
                "--parent-request-id",
                "",
            ],
            "--parent-request-id",
        ),
        (
            [
                "start",
                "--execute",
                "--goal-id",
                "goal-a",
                "--agent-id",
                "lead",
                "--operation-id",
                "op-1",
                "--binding-id",
                "analysis",
                "--brief-file",
                "brief.json",
                "--parent-request-id",
                "   ",
            ],
            "--parent-request-id",
        ),
    ],
)
def test_delegation_rejects_blank_flags(
    tmp_path: Path,
    action_args: list[str],
    expected_fragment: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    registry = tmp_path / "registry.json"
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    config = tmp_path / "bindings.json"
    config.write_text("{}", encoding="utf-8")

    proc, payload = _run_cli(
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime_root),
        "delegation",
        *action_args,
        "--execution-config",
        str(config),
        cwd=outside,
    )

    assert proc.returncode == 1
    assert payload["ok"] is False
    assert expected_fragment in payload["error"]
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("blank_value", ["", "   "])
def test_delegation_rejects_blank_execution_config_and_runtime_root(
    tmp_path: Path,
    blank_value: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    registry = tmp_path / "registry.json"
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    config = tmp_path / "bindings.json"
    config.write_text("{}", encoding="utf-8")

    proc_cfg, payload_cfg = _run_cli(
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime_root),
        "delegation",
        "list",
        "--goal-id",
        "goal-a",
        "--agent-id",
        "lead",
        "--execution-config",
        blank_value,
        cwd=outside,
    )
    assert proc_cfg.returncode == 1
    assert payload_cfg["ok"] is False
    assert "--execution-config" in payload_cfg["error"]

    proc_rt, payload_rt = _run_cli(
        "--registry",
        str(registry),
        "--runtime-root",
        blank_value,
        "delegation",
        "list",
        "--goal-id",
        "goal-a",
        "--agent-id",
        "lead",
        "--execution-config",
        str(config),
        cwd=outside,
    )
    assert proc_rt.returncode == 1
    assert payload_rt["ok"] is False
    assert "--runtime-root" in payload_rt["error"]
    assert list(outside.iterdir()) == []


def test_delegation_rejects_invalid_path_types_and_broken_symlinks(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    registry = tmp_path / "registry.json"
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    config = tmp_path / "bindings.json"
    config.write_text("{}", encoding="utf-8")

    regular_file = tmp_path / "regular-file"
    regular_file.write_text("content\n", encoding="utf-8")
    directory = tmp_path / "some-dir"
    directory.mkdir()
    broken_link = tmp_path / "broken-link"
    broken_link.symlink_to(tmp_path / "missing-target")

    # --execution-config directory & broken symlink
    for bad_cfg, expected in ((directory, "directory"), (broken_link, "broken symbolic link")):
        proc, payload = _run_cli(
            "--registry",
            str(registry),
            "--runtime-root",
            str(runtime_root),
            "delegation",
            "list",
            "--goal-id",
            "goal-a",
            "--agent-id",
            "lead",
            "--execution-config",
            str(bad_cfg),
            cwd=outside,
        )
        assert proc.returncode == 1
        assert payload["ok"] is False
        assert "--execution-config" in payload["error"]
        assert expected in payload["error"]

    # --brief-file directory & broken symlink
    for bad_brief, expected in ((directory, "directory"), (broken_link, "broken symbolic link")):
        proc, payload = _run_cli(
            "--registry",
            str(registry),
            "--runtime-root",
            str(runtime_root),
            "delegation",
            "start",
            "--execute",
            "--goal-id",
            "goal-a",
            "--agent-id",
            "lead",
            "--operation-id",
            "op-1",
            "--binding-id",
            "analysis",
            "--execution-config",
            str(config),
            "--brief-file",
            str(bad_brief),
            cwd=outside,
        )
        assert proc.returncode == 1
        assert payload["ok"] is False
        assert "--brief-file" in payload["error"]
        assert expected in payload["error"]

    # --runtime-root regular file & broken symlink
    for bad_rt, expected in ((regular_file, "regular file"), (broken_link, "broken symbolic link")):
        proc, payload = _run_cli(
            "--registry",
            str(registry),
            "--runtime-root",
            str(bad_rt),
            "delegation",
            "list",
            "--goal-id",
            "goal-a",
            "--agent-id",
            "lead",
            "--execution-config",
            str(config),
            cwd=outside,
        )
        assert proc.returncode == 1
        assert payload["ok"] is False
        assert "--runtime-root" in payload["error"]
        assert expected in payload["error"]

    # --registry broken symlink via CLI subprocess (directory registry is tested on handler)
    proc_reg, payload_reg = _run_cli(
        "--registry",
        str(broken_link),
        "--runtime-root",
        str(runtime_root),
        "delegation",
        "list",
        "--goal-id",
        "goal-a",
        "--agent-id",
        "lead",
        "--execution-config",
        str(config),
        cwd=outside,
    )
    assert proc_reg.returncode == 1
    assert payload_reg["ok"] is False
    assert "--registry" in payload_reg["error"]
    assert "broken symbolic link" in payload_reg["error"]


def test_handler_rejects_directory_registry(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    registry_dir = tmp_path / "registry-dir"
    registry_dir.mkdir()
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    config = tmp_path / "bindings.json"
    config.write_text("{}", encoding="utf-8")
    args = argparse.Namespace(
        delegation_action="list",
        goal_id="goal-a",
        agent_id="lead",
        execution_config=str(config),
        operation_id=None,
        consumer_operation_id=None,
        binding_id=None,
        brief_file=None,
        parent_request_id=None,
        limit=None,
        cursor=None,
        execute=False,
        runtime_root=None,
    )

    rc = delegation.handle_delegation(args, registry_dir, runtime_root)
    payload = json.loads(capsys.readouterr().out)
    assert rc == 1
    assert payload["ok"] is False
    assert "--registry" in payload["error"]
    assert "directory" in payload["error"]


@pytest.mark.parametrize("raw_json", ["[]", '"hello"', "123", "null"])
def test_start_rejects_non_object_brief_json(
    service: tuple[Path, Any],
    tmp_path: Path,
    raw_json: str,
) -> None:
    root, runner = service
    outside = tmp_path / "outside"
    outside.mkdir()
    bad_brief = tmp_path / "bad-brief.json"
    bad_brief.write_text(raw_json, encoding="utf-8")

    proc, payload = _run_cli(
        "--registry",
        str(runner.registry),
        "--runtime-root",
        str(runner.root),
        "delegation",
        "start",
        "--execute",
        "--goal-id",
        runner.goal_id,
        "--agent-id",
        runner.agent_id,
        "--operation-id",
        "op-non-object",
        "--binding-id",
        "analysis",
        "--execution-config",
        str(runner.config),
        "--brief-file",
        str(bad_brief),
        cwd=outside,
    )

    assert proc.returncode == 1
    assert payload["ok"] is False
    assert "JSON object" in payload["error"]
    assert not (root / "host-started").exists()


@pytest.mark.skipif(os.name != "posix", reason="POSIX ~user expansion behavior")
def test_unresolvable_tilde_user_returns_structured_error(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    registry = tmp_path / "registry.json"
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    config = tmp_path / "bindings.json"
    config.write_text("{}", encoding="utf-8")

    proc_cfg, payload_cfg = _run_cli(
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime_root),
        "delegation",
        "list",
        "--goal-id",
        "goal-a",
        "--agent-id",
        "lead",
        "--execution-config",
        "~loopx-missing-account/bindings.json",
        cwd=outside,
    )
    assert proc_cfg.returncode == 1
    assert payload_cfg["ok"] is False
    assert "--execution-config" in payload_cfg["error"]
    assert "home directory" in payload_cfg["error"]

    proc_brief, payload_brief = _run_cli(
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime_root),
        "delegation",
        "start",
        "--execute",
        "--goal-id",
        "goal-a",
        "--agent-id",
        "lead",
        "--operation-id",
        "op-1",
        "--binding-id",
        "analysis",
        "--execution-config",
        str(config),
        "--brief-file",
        "~loopx-missing-account/brief.json",
        cwd=outside,
    )
    assert proc_brief.returncode == 1
    assert payload_brief["ok"] is False
    assert "--brief-file" in payload_brief["error"]
    assert "home directory" in payload_brief["error"]

    # Direct handler coverage for --runtime-root and --registry home expansion.
    for rt_override, reg_path, expected in (
        ("~loopx-missing-account/runtime", registry, "--runtime-root"),
        (None, Path("~loopx-missing-account/registry.json"), "--registry"),
    ):
        args = argparse.Namespace(
            delegation_action="list",
            goal_id="goal-a",
            agent_id="lead",
            execution_config=str(config),
            operation_id=None,
            consumer_operation_id=None,
            binding_id=None,
            brief_file=None,
            parent_request_id=None,
            limit=None,
            cursor=None,
            execute=False,
            runtime_root=rt_override,
        )
        rc = delegation.handle_delegation(args, reg_path, runtime_root)
        out = json.loads(capsys.readouterr().out)
        assert rc == 1
        assert out["ok"] is False
        assert expected in out["error"]
        assert "home directory" in out["error"]


def test_list_expands_tilde_execution_config_from_external_cwd(
    service: tuple[Path, Any],
    tmp_path: Path,
) -> None:
    _root, runner = service
    fake_home = tmp_path / "fake-home"
    fake_home.mkdir()
    home_config = fake_home / "bindings.json"
    home_config.write_text(runner.config.read_text(encoding="utf-8"), encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir()

    proc, payload = _run_cli(
        "--registry",
        str(runner.registry),
        "--runtime-root",
        str(runner.root),
        "delegation",
        "list",
        "--goal-id",
        runner.goal_id,
        "--agent-id",
        runner.agent_id,
        "--execution-config",
        "~/bindings.json",
        cwd=outside,
        env={"HOME": str(fake_home), "USERPROFILE": str(fake_home)},
    )

    assert proc.returncode == 0
    assert payload["ok"] is True
    assert payload["bindings"] == [
        {"id": "analysis", "agent_id": "analyst", "todo_id": "todo_analyst-initial"}
    ]
    assert list(outside.iterdir()) == []


def test_delegation_rejects_broken_and_file_parent_ancestors_allows_valid_symlink_parent(
    service: tuple[Path, Any],
    tmp_path: Path,
) -> None:
    _root, runner = service
    outside = tmp_path / "outside"
    outside.mkdir()
    broken_link = tmp_path / "broken-parent"
    broken_link.symlink_to(tmp_path / "missing-target")
    regular_file = tmp_path / "regular-parent"
    regular_file.write_text("file\n", encoding="utf-8")
    valid_target = tmp_path / "valid-target"
    valid_target.mkdir()
    valid_link = tmp_path / "valid-parent"
    valid_link.symlink_to(valid_target)
    copied_cfg = valid_target / "bindings.json"
    copied_cfg.write_text(runner.config.read_text(encoding="utf-8"), encoding="utf-8")

    for parent, fragment in ((broken_link, "broken symbolic link"), (regular_file, "regular file")):
        proc_cfg, payload_cfg = _run_cli(
            "--registry",
            str(runner.registry),
            "--runtime-root",
            str(runner.root),
            "delegation",
            "list",
            "--goal-id",
            runner.goal_id,
            "--agent-id",
            runner.agent_id,
            "--execution-config",
            str(parent / "bindings.json"),
            cwd=outside,
        )
        assert proc_cfg.returncode == 1
        assert payload_cfg["ok"] is False
        assert "--execution-config" in payload_cfg["error"]
        assert fragment in payload_cfg["error"]

        proc_rt, payload_rt = _run_cli(
            "--registry",
            str(runner.registry),
            "--runtime-root",
            str(parent / "rt"),
            "delegation",
            "list",
            "--goal-id",
            runner.goal_id,
            "--agent-id",
            runner.agent_id,
            "--execution-config",
            str(runner.config),
            cwd=outside,
        )
        assert proc_rt.returncode == 1
        assert payload_rt["ok"] is False
        assert "--runtime-root" in payload_rt["error"]
        assert fragment in payload_rt["error"]

    proc_ok, payload_ok = _run_cli(
        "--registry",
        str(runner.registry),
        "--runtime-root",
        str(runner.root),
        "delegation",
        "list",
        "--goal-id",
        runner.goal_id,
        "--agent-id",
        runner.agent_id,
        "--execution-config",
        str(valid_link / "bindings.json"),
        cwd=outside,
    )
    assert proc_ok.returncode == 0
    assert payload_ok["ok"] is True
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("rel_path", ["missing/../broken", "missing/../broken/bindings.json"])
def test_delegation_rejects_broken_link_via_missing_dotdot(
    tmp_path: Path,
    rel_path: str,
) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    registry = tmp_path / "registry.json"
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    absent = outside / "absent"
    (outside / "broken").symlink_to(absent)

    proc, payload = _run_cli(
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime_root),
        "delegation",
        "list",
        "--goal-id",
        "goal-a",
        "--agent-id",
        "lead",
        "--execution-config",
        rel_path,
        cwd=outside,
    )
    assert proc.returncode == 1
    assert payload["ok"] is False
    assert "--execution-config" in payload["error"]
    assert "broken symbolic link" in payload["error"]
    assert not absent.exists()
