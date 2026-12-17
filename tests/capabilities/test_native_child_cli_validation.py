from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from loopx.capabilities.multi_subagent import cli as native_child_cli


def _isolated_env(home: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env.pop("HOMEDRIVE", None)
    env.pop("HOMEPATH", None)
    return env


def _write_registry(
    tmp_path: Path,
    *,
    goal_id: str = "goal-native",
    agent_id: str = "coordinator",
) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "goals": [
                    {
                        "id": goal_id,
                        "repo": str(repo),
                        "status": "active",
                        "registered_agents": [agent_id],
                        "spawn_policy": {
                            "mode": "multi_subagent",
                            "allowed": True,
                            "max_children": 4,
                        },
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return registry


def _run_cli(
    *args: str,
    cwd: Path,
    module: str = "loopx.entrypoint",
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", module, *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )


def _invoke_handler(
    *,
    registry: Path,
    runtime_root: Path,
    action: str = "read",
    goal_id: str = "goal-native",
    agent_id: str = "coordinator",
    turn_instance_id: str = "turn-1",
    goal_instance_id: str | None = None,
    raw_runtime_root: str | None = None,
    operation_id: str | None = None,
    stage: str | None = None,
    operation: str | None = None,
    outcome: str | None = None,
    entrypoint_id: str | None = None,
    reason_code: str | None = None,
    evidence_ref: str | None = None,
    validation_ref: str | None = None,
    result_id: str | None = None,
    disposition: str | None = None,
    execute: bool = False,
) -> tuple[int, dict[str, Any]]:
    payloads: list[dict[str, Any]] = []
    args = argparse.Namespace(
        command="native-child",
        native_child_action=action,
        goal_id=goal_id,
        agent_id=agent_id,
        turn_instance_id=turn_instance_id,
        goal_instance_id=goal_instance_id,
        runtime_root=raw_runtime_root,
        operation_id=operation_id,
        stage=stage,
        operation=operation,
        outcome=outcome,
        entrypoint_id=entrypoint_id,
        reason_code=reason_code,
        evidence_ref=evidence_ref,
        validation_ref=validation_ref,
        result_id=result_id,
        disposition=disposition,
        execute=execute,
    )
    rc = native_child_cli.handle_native_child_command(
        args,
        registry,
        runtime_root,
        lambda payload, *_rest: payloads.append(payload),
        lambda *_args: "json",
    )
    assert rc is not None and len(payloads) == 1
    return rc, payloads[0]


@pytest.mark.parametrize(
    ("flag", "value"),
    [
        ("--goal-id", ""),
        ("--goal-id", "   "),
        ("--goal-id", " goal-native "),
        ("--goal-id", "../escape"),
        ("--goal-id", "a/b"),
        ("--goal-id", "a\\b"),
        ("--goal-id", ".."),
        ("--agent-id", ""),
        ("--agent-id", "   "),
        ("--agent-id", " coordinator "),
        ("--turn-instance-id", ""),
        ("--turn-instance-id", "   "),
        ("--turn-instance-id", " turn-1 "),
        ("--turn-instance-id", "turn-1\nnext"),
        ("--goal-instance-id", ""),
        ("--goal-instance-id", "   "),
        ("--goal-instance-id", " gi-1 "),
    ],
)
@pytest.mark.parametrize("action", ["read", "acknowledge-result"])
def test_cli_rejects_blank_padded_and_malformed_identifiers(
    tmp_path: Path, action: str, flag: str, value: str
) -> None:
    registry = _write_registry(tmp_path)
    runtime_root = tmp_path / "rt"
    base: dict[str, str] = {
        "--goal-id": "goal-native",
        "--agent-id": "coordinator",
        "--turn-instance-id": "turn-1",
    }
    if action == "acknowledge-result":
        base["--result-id"] = "ncr_1"
        base["--disposition"] = "accepted"
    base[flag] = value
    argv = [
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime_root),
        "--format",
        "json",
        "native-child",
        action,
    ]
    for key, item in base.items():
        argv.extend([key, item])

    proc = _run_cli(*argv, cwd=tmp_path)
    assert proc.returncode == 1
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["error"]
    assert str(tmp_path) not in payload["error"]


@pytest.mark.parametrize(
    "extra_args",
    [
        ["--operation-id", ""],
        ["--outcome", ""],
        ["--entrypoint-id", ""],
        ["--reason-code", ""],
        ["--evidence-ref", ""],
        ["--validation-ref", ""],
        ["--result-id", ""],
        ["--stage", "decision"],
        ["--operation", "spawn"],
        ["--disposition", "accepted"],
        ["--execute"],
    ],
)
def test_read_rejects_empty_and_disallowed_flags_without_truthiness_bypass(
    tmp_path: Path, extra_args: list[str]
) -> None:
    registry = _write_registry(tmp_path)
    runtime_root = tmp_path / "rt"
    proc = _run_cli(
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime_root),
        "--format",
        "json",
        "native-child",
        "read",
        "--goal-id",
        "goal-native",
        "--agent-id",
        "coordinator",
        "--turn-instance-id",
        "turn-1",
        *extra_args,
        cwd=tmp_path,
    )
    assert proc.returncode == 1
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert "read accepts only" in payload["error"]


@pytest.mark.parametrize(
    "extra_args",
    [
        ["--result-id", "", "--disposition", "accepted"],
        ["--result-id", "   ", "--disposition", "accepted"],
        ["--result-id", " ncr_1 ", "--disposition", "accepted"],
        ["--result-id", "ncr_1"],
        ["--disposition", "accepted"],
        ["--result-id", "ncr_1", "--disposition", "accepted", "--operation-id", ""],
        ["--result-id", "ncr_1", "--disposition", "accepted", "--outcome", ""],
        ["--result-id", "ncr_1", "--disposition", "accepted", "--entrypoint-id", ""],
        ["--result-id", "ncr_1", "--disposition", "accepted", "--reason-code", ""],
        ["--result-id", "ncr_1", "--disposition", "accepted", "--evidence-ref", ""],
        ["--result-id", "ncr_1", "--disposition", "accepted", "--validation-ref", ""],
        ["--result-id", "ncr_1", "--disposition", "accepted", "--stage", "decision"],
        ["--result-id", "ncr_1", "--disposition", "accepted", "--operation", "spawn"],
    ],
)
def test_acknowledge_result_rejects_blank_result_id_and_empty_record_flags(
    tmp_path: Path, extra_args: list[str]
) -> None:
    registry = _write_registry(tmp_path)
    runtime_root = tmp_path / "rt"
    proc = _run_cli(
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime_root),
        "--format",
        "json",
        "native-child",
        "acknowledge-result",
        "--goal-id",
        "goal-native",
        "--agent-id",
        "coordinator",
        "--turn-instance-id",
        "turn-1",
        *extra_args,
        cwd=tmp_path,
    )
    assert proc.returncode == 1
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["error"]


@pytest.mark.parametrize(
    ("extra_args", "expected_error"),
    [
        (
            [
                "--operation-id",
                "op-1",
                "--stage",
                "decision",
                "--outcome",
                "started",
                "--result-id",
                "",
            ],
            "result acknowledgement fields",
        ),
        (
            [
                "--operation-id",
                "op-1",
                "--stage",
                "decision",
                "--outcome",
                "started",
                "--disposition",
                "accepted",
            ],
            "result acknowledgement fields",
        ),
        (
            ["--operation-id", "   ", "--stage", "decision", "--outcome", "started"],
            "--operation-id must be non-empty",
        ),
        (
            ["--operation-id", "op-1", "--stage", "decision", "--outcome", "   "],
            "--outcome must be non-empty",
        ),
        (
            [
                "--operation-id",
                "op-1",
                "--stage",
                "decision",
                "--outcome",
                "started",
                "--entrypoint-id",
                "",
            ],
            "--entrypoint-id must be non-empty",
        ),
        (
            [
                "--operation-id",
                "op-1",
                "--stage",
                "result",
                "--outcome",
                "failed",
                "--reason-code",
                "   ",
            ],
            "--reason-code must be non-empty",
        ),
        (
            [
                "--operation-id",
                "op-1",
                "--stage",
                "review",
                "--outcome",
                "accepted",
                "--evidence-ref",
                "",
            ],
            "--evidence-ref must be non-empty",
        ),
        (
            [
                "--operation-id",
                "op-1",
                "--stage",
                "review",
                "--outcome",
                "accepted",
                "--validation-ref",
                "   ",
            ],
            "--validation-ref must be non-empty",
        ),
    ],
)
def test_record_rejects_empty_ack_flags_and_blank_record_values(
    tmp_path: Path, extra_args: list[str], expected_error: str
) -> None:
    registry = _write_registry(tmp_path)
    runtime_root = tmp_path / "rt"
    proc = _run_cli(
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime_root),
        "--format",
        "json",
        "native-child",
        "record",
        "--goal-id",
        "goal-native",
        "--agent-id",
        "coordinator",
        "--turn-instance-id",
        "turn-1",
        *extra_args,
        cwd=tmp_path,
    )
    assert proc.returncode == 1
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert expected_error in payload["error"]


@pytest.mark.parametrize("blank_runtime_root", ["", "   "])
@pytest.mark.parametrize("module", ["loopx.entrypoint", "loopx.cli"])
def test_cli_rejects_explicit_blank_runtime_root(
    tmp_path: Path, blank_runtime_root: str, module: str
) -> None:
    registry = _write_registry(tmp_path)
    proc = _run_cli(
        "--registry",
        str(registry),
        "--runtime-root",
        blank_runtime_root,
        "--format",
        "json",
        "native-child",
        "read",
        "--goal-id",
        "goal-native",
        "--agent-id",
        "coordinator",
        "--turn-instance-id",
        "turn-1",
        cwd=tmp_path,
        module=module,
    )
    assert proc.returncode == 1
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert "--runtime-root must be a non-empty directory path" in payload["error"]


def test_runtime_root_rejects_file_parent_broken_symlink_and_unknown_tilde(
    tmp_path: Path,
) -> None:
    registry = _write_registry(tmp_path)
    regular_file = tmp_path / "not-a-dir"
    regular_file.write_text("x", encoding="utf-8")

    rc, payload = _invoke_handler(
        registry=registry,
        runtime_root=regular_file,
        raw_runtime_root=str(regular_file),
    )
    assert rc == 1 and payload["ok"] is False
    assert "--runtime-root must be a directory" in payload["error"]
    assert str(tmp_path) not in payload["error"]

    rc, payload = _invoke_handler(
        registry=registry,
        runtime_root=regular_file / "child",
        raw_runtime_root=str(regular_file / "child"),
    )
    assert rc == 1 and payload["ok"] is False
    assert "--runtime-root parent path must be a directory" in payload["error"]

    if os.name != "nt":
        broken_rt = tmp_path / "broken-rt"
        broken_rt.symlink_to(tmp_path / "missing-rt-target")
        rc, payload = _invoke_handler(
            registry=registry,
            runtime_root=broken_rt,
            raw_runtime_root=str(broken_rt),
        )
        assert rc == 1 and payload["ok"] is False
        assert "broken symlink" in payload["error"]

        broken_parent = tmp_path / "broken-parent"
        broken_parent.symlink_to(tmp_path / "missing-parent-dir")
        rc, payload = _invoke_handler(
            registry=registry,
            runtime_root=broken_parent / "rt",
            raw_runtime_root=str(broken_parent / "rt"),
        )
        assert rc == 1 and payload["ok"] is False
        assert "broken symlink" in payload["error"]

        fifo = tmp_path / "rt.fifo"
        os.mkfifo(fifo)
        rc, payload = _invoke_handler(
            registry=registry,
            runtime_root=fifo,
            raw_runtime_root=str(fifo),
        )
        assert rc == 1 and payload["ok"] is False
        assert "--runtime-root must be a directory" in payload["error"]

        unknown_tilde = Path("~loopx-missing-user-xyz/rt")
        rc, payload = _invoke_handler(
            registry=registry,
            runtime_root=unknown_tilde,
            raw_runtime_root=str(unknown_tilde),
        )
        assert rc == 1 and payload["ok"] is False
        assert "home directory" in payload["error"]
        assert "loopx-missing-user-xyz" not in payload["error"]


def test_positive_controls_tilde_symlink_and_trailing_space_runtime_root(
    tmp_path: Path,
) -> None:
    registry = _write_registry(tmp_path)
    home = tmp_path / "isolated-home"
    home.mkdir()
    (home / "rt-home").mkdir()

    proc = _run_cli(
        "--registry",
        str(registry),
        "--runtime-root",
        "~/rt-home",
        "--format",
        "json",
        "native-child",
        "read",
        "--goal-id",
        "goal-native",
        "--agent-id",
        "coordinator",
        "--turn-instance-id",
        "turn-1",
        cwd=tmp_path,
        env=_isolated_env(home),
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert json.loads(proc.stdout)["ok"] is True

    if os.name != "nt":
        trailing_dir = tmp_path / "rt-space "
        trailing_dir.mkdir()
        linked_dir = tmp_path / "rt-link"
        linked_dir.symlink_to(trailing_dir)
        for candidate in (trailing_dir, linked_dir):
            proc_ok = _run_cli(
                "--registry",
                str(registry),
                "--runtime-root",
                str(candidate),
                "--format",
                "json",
                "native-child",
                "acknowledge-result",
                "--goal-id",
                "goal-native",
                "--agent-id",
                "coordinator",
                "--turn-instance-id",
                "turn-1",
                "--result-id",
                "ncr_123",
                "--disposition",
                "accepted",
                cwd=tmp_path,
            )
            assert proc_ok.returncode == 0, (proc_ok.stdout, proc_ok.stderr)
            body = json.loads(proc_ok.stdout)
            assert body["ok"] is True and body["preview"] is True


def test_oserror_is_redacted_without_leaking_local_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = _write_registry(tmp_path)
    runtime_root = tmp_path / "rt"
    runtime_root.mkdir()

    def _boom(*_args: Any, **_kwargs: Any) -> Any:
        raise PermissionError(f"cannot read {tmp_path}/secret/private.json")

    monkeypatch.setattr(native_child_cli, "load_native_child_activity", _boom)
    rc, payload = _invoke_handler(registry=registry, runtime_root=runtime_root)
    assert rc == 1 and payload["ok"] is False
    assert payload["error"] == "native child filesystem operation failed"
    assert str(tmp_path) not in payload["error"]
