"""Regression tests for chat-endpoint CLI validation and runtime-root resolution."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest


def _run_chat_endpoint_cli(
    *argv: str,
    cwd: Path,
) -> tuple[subprocess.CompletedProcess[str], dict[str, Any]]:
    proc = subprocess.run(
        [
            sys.executable,
            "-m",
            "loopx.entrypoint",
            "--format",
            "json",
            *argv,
        ],
        cwd=str(cwd),
        text=True,
        capture_output=True,
        timeout=60,
        env={**os.environ, "LOOPX_USAGE_PING": "0"},
    )
    payload = json.loads(proc.stdout) if proc.stdout.strip() else {}
    return proc, payload


def _write_endpoint_config(root: Path, *, agent_id: str = "demo-acp") -> Path:
    exe = root / f"{agent_id}-bin"
    exe.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    exe.chmod(exe.stat().st_mode | stat.S_IXUSR)
    cfg = root / f"{agent_id}.json"
    cfg.write_text(
        json.dumps(
            {
                "agent_id": agent_id,
                "display_name": "Demo ACP",
                "adapter_kind": "acp",
                "transport": "stdio",
                "location": "local",
                "trust_scope": "read_only",
                "command": [str(exe)],
                "workspace_mapping": [],
            }
        ),
        encoding="utf-8",
    )
    return cfg


def test_explicit_runtime_root_skips_broken_dir_and_dangling_registries(
    tmp_path: Path,
) -> None:
    other_cwd = tmp_path / "elsewhere"
    other_cwd.mkdir()

    proj = tmp_path / "proj"
    bad_json = proj / ".loopx" / "registry.json"
    bad_json.parent.mkdir(parents=True)
    bad_json.write_text("{not json", encoding="utf-8")

    dir_reg = tmp_path / "dir-reg"
    dir_reg.mkdir()

    dangling_reg = tmp_path / "dangling-registry.json"
    dangling_reg.symlink_to(tmp_path / "missing-target.json")

    abs_rt = tmp_path / "explicit-abs-rt"
    for reg in (bad_json, dir_reg, dangling_reg):
        proc, payload = _run_chat_endpoint_cli(
            "--registry",
            str(reg),
            "--runtime-root",
            str(abs_rt),
            "chat-endpoint",
            "list",
            cwd=other_cwd,
        )
        assert proc.returncode == 0, proc.stderr or proc.stdout
        assert proc.stderr == ""
        assert payload["ok"] is True
        assert payload["endpoints"] == []

    # Relative --runtime-root skips broken registry and anchors to registry_project_root.
    cfg = _write_endpoint_config(tmp_path, agent_id="rel-override-acp")
    add_proc, add_payload = _run_chat_endpoint_cli(
        "--registry",
        str(bad_json),
        "--runtime-root",
        ".custom-rt",
        "chat-endpoint",
        "add",
        "--config",
        str(cfg),
        cwd=other_cwd,
    )
    assert add_proc.returncode == 0, add_proc.stderr or add_proc.stdout
    assert add_payload["ok"] is True
    assert (proj / ".custom-rt" / "chat").is_dir()
    assert not (other_cwd / ".custom-rt").exists()


def test_off_cwd_relative_common_runtime_root_round_trip(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    reg = proj / ".loopx" / "registry.json"
    reg.parent.mkdir(parents=True)
    reg.write_text(
        json.dumps({"schema_version": "0.1", "common_runtime_root": ".loopx-rt", "goals": []}),
        encoding="utf-8",
    )
    other_cwd = tmp_path / "other"
    other_cwd.mkdir()
    cfg = _write_endpoint_config(tmp_path, agent_id="proj-rt-acp")

    add_proc, add_payload = _run_chat_endpoint_cli(
        "--registry",
        str(reg),
        "chat-endpoint",
        "add",
        "--config",
        str(cfg),
        cwd=other_cwd,
    )
    assert add_proc.returncode == 0, add_proc.stderr or add_proc.stdout
    assert add_payload["ok"] is True
    assert (proj / ".loopx-rt" / "chat").is_dir()
    assert not (other_cwd / ".loopx-rt").exists()

    list_proc, list_payload = _run_chat_endpoint_cli(
        "--registry",
        str(reg),
        "chat-endpoint",
        "list",
        cwd=other_cwd,
    )
    assert list_proc.returncode == 0
    assert [e["agent_id"] for e in list_payload["endpoints"]] == ["proj-rt-acp"]

    rem_proc, rem_payload = _run_chat_endpoint_cli(
        "--registry",
        str(reg),
        "chat-endpoint",
        "remove",
        "--agent-id",
        "proj-rt-acp",
        cwd=other_cwd,
    )
    assert rem_proc.returncode == 0
    assert rem_payload["ok"] is True
    assert rem_payload["action"] == "removed"
    assert not (other_cwd / ".loopx-rt").exists()


@pytest.mark.parametrize(
    ("extra_top", "sub_argv", "expected_fragment"),
    [
        (["--runtime-root", ""], ["chat-endpoint", "list"], "--runtime-root must not be blank"),
        (["--runtime-root", "   "], ["chat-endpoint", "list"], "--runtime-root must not be blank"),
        ([], ["chat-endpoint", "add", "--config", ""], "--config must not be blank"),
        ([], ["chat-endpoint", "add", "--config", "   "], "--config must not be blank"),
        ([], ["chat-endpoint", "remove", "--agent-id", ""], "--agent-id must not be blank"),
        ([], ["chat-endpoint", "remove", "--agent-id", "   "], "--agent-id must not be blank"),
        ([], ["chat-endpoint", "list", "--config", "foo.json"], "--config is only valid for chat-endpoint add"),
        ([], ["chat-endpoint", "remove", "--agent-id", "a1", "--config", "foo.json"], "--config is only valid for chat-endpoint add"),
        ([], ["chat-endpoint", "list", "--agent-id", "a1"], "--agent-id is only valid for chat-endpoint remove"),
        ([], ["chat-endpoint", "add", "--config", "foo.json", "--agent-id", "a1"], "--agent-id is only valid for chat-endpoint remove"),
        ([], ["chat-endpoint", "inspect-steward", "--agent-id", "a1"], "--agent-id is only valid for chat-endpoint remove"),
    ],
)
def test_chat_endpoint_rejects_blank_and_mismatched_flags(
    tmp_path: Path,
    extra_top: list[str],
    sub_argv: list[str],
    expected_fragment: str,
) -> None:
    reg = tmp_path / "proj" / ".loopx" / "registry.json"
    reg.parent.mkdir(parents=True)
    reg.write_text(
        json.dumps({"schema_version": "0.1", "common_runtime_root": ".loopx-rt", "goals": []}),
        encoding="utf-8",
    )
    other_cwd = tmp_path / "other"
    other_cwd.mkdir()

    proc, payload = _run_chat_endpoint_cli(
        "--registry",
        str(reg),
        *extra_top,
        *sub_argv,
        cwd=other_cwd,
    )
    assert proc.returncode == 1
    assert proc.stderr == ""
    assert payload["ok"] is False
    assert payload["schema_version"] == "loopx_chat_endpoint_binding_v1"
    assert expected_fragment in payload["error"]
    assert not (other_cwd / "   ").exists()


def test_chat_endpoint_rejects_broken_registry_symlink_without_override(
    tmp_path: Path,
) -> None:
    dangling_reg = tmp_path / "dangling-registry.json"
    dangling_reg.symlink_to(tmp_path / "missing.json")

    proc, payload = _run_chat_endpoint_cli(
        "--registry",
        str(dangling_reg),
        "chat-endpoint",
        "list",
        cwd=tmp_path,
    )
    assert proc.returncode == 1
    assert proc.stderr == ""
    assert payload["ok"] is False
    assert "broken" in payload["error"]


@pytest.mark.parametrize("bad_common", ["", "   ", 123, ["bad"]])
def test_chat_endpoint_rejects_invalid_common_runtime_root(
    tmp_path: Path,
    bad_common: Any,
) -> None:
    reg = tmp_path / "registry.json"
    reg.write_text(json.dumps({"common_runtime_root": bad_common, "goals": []}), encoding="utf-8")

    proc, payload = _run_chat_endpoint_cli(
        "--registry",
        str(reg),
        "chat-endpoint",
        "list",
        cwd=tmp_path,
    )
    assert proc.returncode == 1
    assert proc.stderr == ""
    assert payload["ok"] is False
    assert "common_runtime_root" in payload["error"]


def test_chat_endpoint_rejects_file_and_dangling_symlink_runtime_root(
    tmp_path: Path,
) -> None:
    reg_file = tmp_path / "not-a-dir.txt"
    reg_file.write_text("file\n", encoding="utf-8")
    dangling_rt = tmp_path / "dangling-rt"
    dangling_rt.symlink_to(tmp_path / "nonexistent-rt")

    for target in (reg_file, dangling_rt):
        proc, payload = _run_chat_endpoint_cli(
            "--runtime-root",
            str(target),
            "chat-endpoint",
            "list",
            cwd=tmp_path,
        )
        assert proc.returncode == 1
        assert proc.stderr == ""
        assert payload["ok"] is False
        assert "must be a directory" in payload["error"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX ~user home expansion behavior")
def test_chat_endpoint_handles_unknown_tilde_user_without_traceback(
    tmp_path: Path,
) -> None:
    reg = tmp_path / "registry.json"
    reg.write_text(json.dumps({"goals": []}), encoding="utf-8")

    for argv, expected in (
        (["--registry", str(reg), "--runtime-root", "~loopx-missing-account/rt", "chat-endpoint", "list"], "--runtime-root"),
        (["--registry", str(reg), "--runtime-root", str(tmp_path / "rt"), "chat-endpoint", "add", "--config", "~loopx-missing-account/cfg.json"], "--config"),
    ):
        proc, payload = _run_chat_endpoint_cli(*argv, cwd=tmp_path)
        assert proc.returncode == 1
        assert proc.stderr == ""
        assert payload["ok"] is False
        assert expected in payload["error"]


def test_chat_endpoint_rejects_nested_dangling_ancestor_and_preserves_trailing_space_paths(
    tmp_path: Path,
) -> None:
    dangling_parent = tmp_path / "dangling-parent"
    dangling_parent.symlink_to(tmp_path / "missing-parent")
    file_parent = tmp_path / "file-parent"
    file_parent.write_text("file", encoding="utf-8")

    for bad_rt in (
        dangling_parent / "nested" / "rt",
        file_parent / "nested" / "rt",
    ):
        proc, payload = _run_chat_endpoint_cli(
            "--runtime-root", str(bad_rt), "chat-endpoint", "list", cwd=tmp_path
        )
        assert proc.returncode == 1
        assert proc.stderr == ""
        assert payload["ok"] is False
        assert "must be a directory" in payload["error"]
    assert not (tmp_path / "missing-parent").exists()

    real_parent = tmp_path / "real-parent"
    real_parent.mkdir()
    symlink_parent = tmp_path / "symlink-parent"
    symlink_parent.symlink_to(real_parent)
    spaced_rt = symlink_parent / "rt-space "
    proc, payload = _run_chat_endpoint_cli(
        "--runtime-root", str(spaced_rt), "chat-endpoint", "list", cwd=tmp_path
    )
    assert proc.returncode == 0
    assert payload["ok"] is True
