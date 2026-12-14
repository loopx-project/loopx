from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from loopx.cli_commands import turn_controller_input, turn_managed_step


VALID_TURN_KEY = "sha256:" + ("0" * 64)


def _run_cli(
    argv: list[str],
    *,
    cwd: Path,
    module: str = "loopx.entrypoint",
    stdin_bytes: bytes | None = None,
) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [sys.executable, "-m", module, *argv],
        cwd=cwd,
        input=stdin_bytes,
        capture_output=True,
        check=False,
        timeout=15,
    )


def _write_registry(path: Path, runtime_root: Path) -> Path:
    path.write_text(
        json.dumps(
            {
                "schema_version": "loopx_registry_v0",
                "common_runtime_root": str(runtime_root),
                "goals": [
                    {
                        "id": "goal-1",
                        "status": "active",
                        "repo": ".",
                        "state_file": "ACTIVE_GOAL_STATE.md",
                        "coordination": {"registered_agents": ["agent-1"]},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return path


def _assert_error(
    result: subprocess.CompletedProcess[bytes],
    *,
    forbidden: tuple[str, ...] = (),
) -> dict[str, object]:
    stdout = result.stdout.decode("utf-8", errors="replace")
    stderr = result.stderr.decode("utf-8", errors="replace")
    assert result.returncode == 1, f"rc={result.returncode} stdout={stdout!r} stderr={stderr!r}"
    assert "Traceback" not in stdout
    assert "Traceback" not in stderr
    payload = json.loads(stdout)
    assert isinstance(payload, dict)
    assert payload["ok"] is False
    assert isinstance(payload["error"], str) and payload["error"].strip()
    for secret in forbidden:
        assert secret not in stdout
        assert secret not in stderr
    return payload


@pytest.mark.parametrize("module", ["loopx.cli", "loopx.entrypoint"])
def test_turn_managed_step_cli_validation_fails_closed_without_path_leaks(
    tmp_path: Path,
    module: str,
) -> None:
    runtime_root = tmp_path / "runtime"
    registry_path = _write_registry(tmp_path / "registry.json", runtime_root)
    plain_file = tmp_path / "not-a-dir"
    plain_file.write_text("x\n", encoding="utf-8")
    dangling = tmp_path / "dangling-rt"
    dangling.symlink_to(tmp_path / "missing-target")
    reg_dir = tmp_path / "reg-dir"
    reg_dir.mkdir()

    cases = [
        # Blank, file, dangling, and file-parent --runtime-root.
        ["--registry", str(registry_path), "--runtime-root", "", "--format", "json", "turn", "managed-step", "--goal-id", "goal-1", "--agent-id", "agent-1", "--turn-key", VALID_TURN_KEY],
        ["--registry", str(registry_path), "--runtime-root", "   ", "--format", "json", "turn", "managed-step", "--goal-id", "goal-1", "--agent-id", "agent-1", "--turn-key", VALID_TURN_KEY],
        ["--registry", str(registry_path), "--runtime-root", str(plain_file), "--format", "json", "turn", "managed-step", "--goal-id", "goal-1", "--agent-id", "agent-1", "--turn-key", VALID_TURN_KEY],
        ["--registry", str(registry_path), "--runtime-root", str(dangling), "--format", "json", "turn", "managed-step", "--goal-id", "goal-1", "--agent-id", "agent-1", "--turn-key", VALID_TURN_KEY],
        ["--registry", str(registry_path), "--runtime-root", str(plain_file / "child"), "--format", "json", "turn", "managed-step", "--goal-id", "goal-1", "--agent-id", "agent-1", "--turn-key", VALID_TURN_KEY],
        # Directory and dangling --registry.
        ["--registry", str(reg_dir), "--runtime-root", str(runtime_root), "--format", "json", "turn", "managed-step", "--goal-id", "goal-1", "--agent-id", "agent-1", "--turn-key", VALID_TURN_KEY],
        ["--registry", str(dangling), "--runtime-root", str(runtime_root), "--format", "json", "turn", "managed-step", "--goal-id", "goal-1", "--agent-id", "agent-1", "--turn-key", VALID_TURN_KEY],
        # Blank/traversal identifiers and non-positive observed bounds.
        ["--registry", str(registry_path), "--runtime-root", str(runtime_root), "--format", "json", "turn", "managed-step", "--goal-id", "../evil", "--agent-id", "agent-1", "--turn-key", VALID_TURN_KEY],
        ["--registry", str(registry_path), "--runtime-root", str(runtime_root), "--format", "json", "turn", "managed-step", "--goal-id", "   ", "--agent-id", "agent-1", "--turn-key", VALID_TURN_KEY],
        ["--registry", str(registry_path), "--runtime-root", str(runtime_root), "--format", "json", "turn", "managed-step", "--goal-id", "goal-1", "--agent-id", "   ", "--turn-key", VALID_TURN_KEY],
        ["--registry", str(registry_path), "--runtime-root", str(runtime_root), "--format", "json", "turn", "managed-step", "--goal-id", "goal-1", "--agent-id", "agent-1", "--turn-key", "   "],
        ["--registry", str(registry_path), "--runtime-root", str(runtime_root), "--format", "json", "turn", "managed-step", "--goal-id", "goal-1", "--agent-id", "agent-1", "--turn-key", VALID_TURN_KEY, "--observed-attempt", "0"],
        ["--registry", str(registry_path), "--runtime-root", str(runtime_root), "--format", "json", "turn", "managed-step", "--goal-id", "goal-1", "--agent-id", "agent-1", "--turn-key", VALID_TURN_KEY, "--observed-max-attempts", "-1"],
    ]
    for argv in cases:
        res = _run_cli(argv, cwd=tmp_path, module=module)
        payload = _assert_error(res, forbidden=(str(tmp_path),))
        assert payload["schema_version"] == "loopx_turn_managed_step_v0"


@pytest.mark.parametrize("module", ["loopx.cli", "loopx.entrypoint"])
def test_turn_submit_controller_input_cli_validation_fails_closed(
    tmp_path: Path,
    module: str,
) -> None:
    runtime_root = tmp_path / "runtime"
    registry_path = _write_registry(tmp_path / "registry.json", runtime_root)
    plain_file = tmp_path / "not-a-dir"
    plain_file.write_text("x\n", encoding="utf-8")
    dangling = tmp_path / "dangling"
    dangling.symlink_to(tmp_path / "missing")

    def cmd(
        *,
        reg: str | None = None,
        rt: str | None = None,
        goal_id: str = "goal-1",
        agent_id: str = "agent-1",
        turn_key: str = VALID_TURN_KEY,
        session: str = "sess-1",
        seq: str = "1",
        op_id: str = "op-1",
    ) -> list[str]:
        return [
            "--registry",
            str(registry_path) if reg is None else reg,
            "--runtime-root",
            str(runtime_root) if rt is None else rt,
            "--format",
            "json",
            "turn",
            "submit-controller-input",
            "--goal-id",
            goal_id,
            "--agent-id",
            agent_id,
            "--turn-key",
            turn_key,
            "--match-codex-controller-session",
            session,
            "--worker-sequence",
            seq,
            "--operation-id",
            op_id,
            "--execute",
        ]

    cases = [
        (cmd(rt=""), b"hello"),
        (cmd(rt="   "), b"hello"),
        (cmd(rt=str(plain_file)), b"hello"),
        (cmd(rt=str(dangling)), b"hello"),
        (cmd(reg=str(tmp_path / "missing-reg.json")), b"hello"),
        (cmd(reg=str(dangling)), b"hello"),
        (cmd(goal_id="../evil"), b"hello"),
        (cmd(agent_id="   "), b"hello"),
        (cmd(turn_key="   "), b"hello"),
        (cmd(session="   "), b"hello"),
        (cmd(op_id="   "), b"hello"),
        (cmd(seq="0"), b"hello"),
        (cmd(seq="-2"), b"hello"),
        (cmd(), b"   \n"),
        (cmd(), b"\xff\xfe"),
    ]
    for argv, stdin_bytes in cases:
        res = _run_cli(argv, cwd=tmp_path, module=module, stdin_bytes=stdin_bytes)
        payload = _assert_error(res, forbidden=(str(tmp_path),))
        assert payload["error_code"] == "controller_input_unavailable"


@pytest.mark.skipif(os.name != "posix", reason="POSIX FIFO and ~user semantics")
def test_posix_fifo_registry_and_unknown_tilde_user_fail_closed_without_blocking(
    tmp_path: Path,
) -> None:
    runtime_root = tmp_path / "runtime"
    registry_path = _write_registry(tmp_path / "registry.json", runtime_root)
    fifo = tmp_path / "registry.fifo"
    os.mkfifo(fifo)

    # Managed-step: FIFO registry and unknown ~user runtime-root.
    ms_fifo = _run_cli(
        [
            "--registry",
            str(fifo),
            "--runtime-root",
            str(runtime_root),
            "--format",
            "json",
            "turn",
            "managed-step",
            "--goal-id",
            "goal-1",
            "--agent-id",
            "agent-1",
            "--turn-key",
            VALID_TURN_KEY,
        ],
        cwd=tmp_path,
    )
    payload = _assert_error(ms_fifo, forbidden=(str(tmp_path),))
    assert "regular file" in str(payload["error"]).lower()

    ms_tilde = _run_cli(
        [
            "--registry",
            str(registry_path),
            "--runtime-root",
            "~loopx-missing-user-xyz/rt",
            "--format",
            "json",
            "turn",
            "managed-step",
            "--goal-id",
            "goal-1",
            "--agent-id",
            "agent-1",
            "--turn-key",
            VALID_TURN_KEY,
        ],
        cwd=tmp_path,
    )
    payload = _assert_error(ms_tilde)
    assert "home directory" in str(payload["error"]).lower()

    # Submit-controller-input: FIFO registry and unknown ~user runtime-root.
    ci_fifo = _run_cli(
        [
            "--registry",
            str(fifo),
            "--runtime-root",
            str(runtime_root),
            "--format",
            "json",
            "turn",
            "submit-controller-input",
            "--goal-id",
            "goal-1",
            "--agent-id",
            "agent-1",
            "--turn-key",
            VALID_TURN_KEY,
            "--match-codex-controller-session",
            "sess-1",
            "--worker-sequence",
            "1",
            "--operation-id",
            "op-1",
            "--execute",
        ],
        cwd=tmp_path,
        stdin_bytes=b"hello",
    )
    payload = _assert_error(ci_fifo, forbidden=(str(tmp_path),))
    assert "regular file" in str(payload["error"]).lower()

    ci_tilde = _run_cli(
        [
            "--registry",
            str(registry_path),
            "--runtime-root",
            "~loopx-missing-user-xyz/rt",
            "--format",
            "json",
            "turn",
            "submit-controller-input",
            "--goal-id",
            "goal-1",
            "--agent-id",
            "agent-1",
            "--turn-key",
            VALID_TURN_KEY,
            "--match-codex-controller-session",
            "sess-1",
            "--worker-sequence",
            "1",
            "--operation-id",
            "op-1",
            "--execute",
        ],
        cwd=tmp_path,
        stdin_bytes=b"hello",
    )
    payload = _assert_error(ci_tilde)
    assert "home directory" in str(payload["error"]).lower()


def test_oserror_is_sanitized_without_leaking_local_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime_root = tmp_path / "runtime"
    registry_path = _write_registry(tmp_path / "registry.json", runtime_root)

    def _boom(*_args: object, **_kwargs: object) -> object:
        raise PermissionError(13, "Permission denied", str(tmp_path / "secret-dir"))

    monkeypatch.setattr(turn_managed_step, "resolve_goal_command_source", _boom)
    captured_ms: list[dict[str, object]] = []
    args_ms = type(
        "Args",
        (),
        {
            "turn_command": "managed-step",
            "goal_id": "goal-1",
            "agent_id": "agent-1",
            "turn_key": VALID_TURN_KEY,
            "observed_attempt": None,
            "observed_max_attempts": None,
        },
    )()
    rc = turn_managed_step.handle_turn_managed_step(
        args_ms,
        registry_path=registry_path,
        runtime_root_arg=str(runtime_root),
        output_format=lambda _a: "json",
        print_payload=lambda p, _fmt, _r: captured_ms.append(p),
    )
    assert rc == 1
    assert captured_ms and captured_ms[0]["ok"] is False
    assert str(tmp_path) not in str(captured_ms[0]["error"])
    assert "Permission denied" in str(captured_ms[0]["error"])

    monkeypatch.setattr(turn_controller_input, "resolve_goal_command_source", _boom)
    captured_ci: list[dict[str, object]] = []
    args_ci = type(
        "Args",
        (),
        {
            "goal_id": "goal-1",
            "agent_id": "agent-1",
            "turn_key": VALID_TURN_KEY,
            "match_codex_controller_session": "sess-1",
            "worker_sequence": 1,
            "operation_id": "op-1",
        },
    )()

    class _FakeStdin:
        def __init__(self, data: bytes) -> None:
            self.buffer = self
            self._data = data

        def read(self, n: int = -1) -> bytes:
            return self._data if n < 0 else self._data[:n]

    monkeypatch.setattr(sys, "stdin", _FakeStdin(b"operator steering"))
    rc2 = turn_controller_input.handle_controller_input(
        args_ci,
        registry_path=registry_path,
        runtime_root_arg=str(runtime_root),
        output_format=lambda _a: "json",
        print_payload=lambda p, _fmt, _r: captured_ci.append(p),
    )
    assert rc2 == 1
    assert captured_ci and captured_ci[0]["ok"] is False
    assert str(tmp_path) not in str(captured_ci[0]["error"])
    assert "Permission denied" in str(captured_ci[0]["error"])
