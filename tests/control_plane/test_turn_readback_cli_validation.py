from __future__ import annotations

import argparse
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

import pytest

from loopx.cli_commands import (
    turn_controller_input,
    turn_inspection,
    turn_managed_step,
)

SAMPLE_TURN_KEY = (
    "sha256:0000000000000000000000000000000000000000000000000000000000000000"
)


def _write_registry(tmp_path: Path, *, goal_id: str = "goal-turn") -> Path:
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
    stdin_text: str | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", module, *args],
        cwd=cwd,
        env={**os.environ, "LOOPX_USAGE_PING": "0"},
        input=stdin_text,
        capture_output=True,
        text=True,
        timeout=30,
    )


@pytest.mark.parametrize("blank_rt", ["", "   "])
@pytest.mark.parametrize("subcommand", ["inspect-journal", "managed-step", "submit-controller-input"])
def test_turn_subcommands_reject_explicit_blank_runtime_root(
    tmp_path: Path, blank_rt: str, subcommand: str
) -> None:
    registry = _write_registry(tmp_path)
    argv = [
        "--registry",
        str(registry),
        "--runtime-root",
        blank_rt,
        "--format",
        "json",
        "turn",
        subcommand,
        "--goal-id",
        "goal-turn",
        "--agent-id",
        "agent-1",
        "--turn-key",
        SAMPLE_TURN_KEY,
    ]
    if subcommand == "managed-step":
        argv.extend(["--observed-attempt", "1", "--observed-max-attempts", "1"])
    elif subcommand == "submit-controller-input":
        argv.extend(
            [
                "--match-codex-controller-session",
                "sess-1",
                "--worker-sequence",
                "1",
                "--operation-id",
                "op-1",
                "--execute",
            ]
        )

    proc = _run_cli(*argv, cwd=tmp_path, stdin_text="hi" if subcommand == "submit-controller-input" else None)
    assert proc.returncode == 1
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert "--runtime-root must be a non-empty directory path" in payload["error"]


@pytest.mark.parametrize("subcommand", ["inspect-journal", "managed-step", "submit-controller-input"])
def test_turn_subcommands_reject_file_runtime_root_and_dir_registry_without_path_leak(
    tmp_path: Path, subcommand: str
) -> None:
    registry = _write_registry(tmp_path)
    regular_file = tmp_path / "not-a-dir"
    regular_file.write_text("x", encoding="utf-8")
    dir_registry = tmp_path / "reg-dir"
    dir_registry.mkdir()

    for reg_arg, rt_arg, expected in (
        (registry, regular_file, "--runtime-root must be a directory"),
        (dir_registry, tmp_path / "rt", "--registry must be a regular file"),
    ):
        argv = [
            "--registry",
            str(reg_arg),
            "--runtime-root",
            str(rt_arg),
            "--format",
            "json",
            "turn",
            subcommand,
            "--goal-id",
            "goal-turn",
            "--agent-id",
            "agent-1",
            "--turn-key",
            SAMPLE_TURN_KEY,
        ]
        if subcommand == "managed-step":
            argv.extend(["--observed-attempt", "1", "--observed-max-attempts", "1"])
        elif subcommand == "submit-controller-input":
            argv.extend(
                [
                    "--match-codex-controller-session",
                    "sess-1",
                    "--worker-sequence",
                    "1",
                    "--operation-id",
                    "op-1",
                    "--execute",
                ]
            )
        proc = _run_cli(*argv, cwd=tmp_path, stdin_text="hi" if subcommand == "submit-controller-input" else None)
        assert proc.returncode == 1
        assert "Traceback" not in proc.stderr
        payload = json.loads(proc.stdout)
        assert payload["ok"] is False
        assert expected in payload["error"]
        assert str(tmp_path) not in payload["error"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX ~user expansion behavior")
@pytest.mark.parametrize("subcommand", ["inspect-journal", "managed-step", "submit-controller-input"])
def test_turn_subcommands_reject_unknown_tilde_user_runtime_root(
    tmp_path: Path, subcommand: str
) -> None:
    registry = _write_registry(tmp_path)
    argv = [
        "--registry",
        str(registry),
        "--runtime-root",
        "~loopx-missing-user-xyz/rt",
        "--format",
        "json",
        "turn",
        subcommand,
        "--goal-id",
        "goal-turn",
        "--agent-id",
        "agent-1",
        "--turn-key",
        SAMPLE_TURN_KEY,
    ]
    if subcommand == "managed-step":
        argv.extend(["--observed-attempt", "1", "--observed-max-attempts", "1"])
    elif subcommand == "submit-controller-input":
        argv.extend(
            [
                "--match-codex-controller-session",
                "sess-1",
                "--worker-sequence",
                "1",
                "--operation-id",
                "op-1",
                "--execute",
            ]
        )
    proc = _run_cli(*argv, cwd=tmp_path, stdin_text="hi" if subcommand == "submit-controller-input" else None)
    assert proc.returncode == 1
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert "--runtime-root home directory could not be resolved" in payload["error"]
    assert "loopx-missing-user-xyz" not in payload["error"]


@pytest.mark.parametrize(
    ("field", "value", "expected"),
    [
        ("goal_id", "../escape", "single path segment"),
        ("goal_id", "   ", "--goal-id must be non-empty"),
        ("agent_id", "   ", "--agent-id must be non-empty"),
        ("agent_id", " agent-1 ", "leading or trailing whitespace"),
        ("turn_key", "   ", "--turn-key must be non-empty"),
        ("match_codex_controller_session", "   ", "--match-codex-controller-session must be non-empty"),
        ("operation_id", "   ", "--operation-id must be non-empty"),
        ("worker_sequence", 0, "--worker-sequence must be a positive integer"),
        ("worker_sequence", -3, "--worker-sequence must be a positive integer"),
    ],
)
def test_controller_input_validates_flags_before_reading_stdin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, field: str, value: Any, expected: str
) -> None:
    registry = _write_registry(tmp_path)
    rt = tmp_path / "rt"
    rt.mkdir()

    class _ExplodingStdin:
        @property
        def buffer(self) -> Any:
            raise AssertionError("stdin must not be read when CLI flags are invalid")

    monkeypatch.setattr(sys, "stdin", _ExplodingStdin())
    base: dict[str, Any] = {
        "goal_id": "goal-turn",
        "agent_id": "agent-1",
        "turn_key": SAMPLE_TURN_KEY,
        "match_codex_controller_session": "sess-1",
        "worker_sequence": 1,
        "operation_id": "op-1",
    }
    base[field] = value
    printed: list[dict[str, Any]] = []
    rc = turn_controller_input.handle_controller_input(
        argparse.Namespace(**base),
        registry_path=registry,
        runtime_root_arg=str(rt),
        output_format=lambda _a: "json",
        print_payload=lambda payload, _fmt, _render: printed.append(payload),
    )
    assert rc == 1 and len(printed) == 1
    assert printed[0]["ok"] is False
    assert expected in str(printed[0]["error"])


@pytest.mark.skipif(os.name == "nt", reason="POSIX FIFO behavior")
def test_turn_subcommands_reject_fifo_registry_without_blocking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fifo = tmp_path / "reg.fifo"
    os.mkfifo(fifo)
    rt = tmp_path / "rt"
    rt.mkdir()
    monkeypatch.setattr(
        sys, "stdin", type("FakeStdin", (), {"buffer": io.BytesIO(b"hello")})()
    )

    printed: list[dict[str, Any]] = []
    rc = turn_controller_input.handle_controller_input(
        argparse.Namespace(
            goal_id="goal-turn",
            agent_id="agent-1",
            turn_key=SAMPLE_TURN_KEY,
            match_codex_controller_session="sess-1",
            worker_sequence=1,
            operation_id="op-1",
        ),
        registry_path=fifo,
        runtime_root_arg=str(rt),
        output_format=lambda _a: "json",
        print_payload=lambda payload, _fmt, _render: printed.append(payload),
    )
    assert rc == 1 and printed[0]["ok"] is False
    assert "--registry must be a regular file" in str(printed[0]["error"])


def test_turn_subcommands_redact_oserror_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = _write_registry(tmp_path)
    rt = tmp_path / "rt"
    rt.mkdir()

    def _boom(*_args: Any, **_kwargs: Any) -> Any:
        raise PermissionError(f"denied {tmp_path}/secret/turn.json")

    monkeypatch.setattr(turn_managed_step, "_load_journal", _boom)
    printed_ms: list[dict[str, Any]] = []
    rc_ms = turn_managed_step.handle_turn_managed_step(
        argparse.Namespace(
            turn_command="managed-step",
            goal_id="goal-turn",
            agent_id="agent-1",
            turn_key=SAMPLE_TURN_KEY,
            observed_attempt=1,
            observed_max_attempts=1,
        ),
        registry_path=registry,
        runtime_root_arg=str(rt),
        output_format=lambda _a: "json",
        print_payload=lambda payload, _fmt, _render: printed_ms.append(payload),
    )
    assert rc_ms == 1 and printed_ms[0]["ok"] is False
    assert printed_ms[0]["error"] == "turn managed-step filesystem operation failed"
    assert str(tmp_path) not in str(printed_ms[0]["error"])

    monkeypatch.setattr(turn_inspection, "resolve_goal_command_source", _boom)
    printed_ij: list[dict[str, Any]] = []
    rc_ij = turn_inspection.handle_turn_journal_inspection(
        argparse.Namespace(
            turn_command="inspect-journal",
            goal_id="goal-turn",
            agent_id="agent-1",
            turn_key=SAMPLE_TURN_KEY,
            turn_instance_id=None,
            match_codex_controller_session=None,
            retry_failed_turn=False,
            watch=False,
            watch_interval=2.0,
        ),
        registry_path=registry,
        runtime_root_arg=str(rt),
        output_format=lambda _a: "json",
        print_payload=lambda payload, _fmt, _render: printed_ij.append(payload),
    )
    assert rc_ij == 1 and printed_ij[0]["ok"] is False
    assert printed_ij[0]["error"] == "turn journal inspection filesystem operation failed"
    assert str(tmp_path) not in str(printed_ij[0]["error"])
