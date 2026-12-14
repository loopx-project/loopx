from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace

import pytest

from loopx.cli_commands import opencode2_goal_worker as worker_mod
from loopx.cli_commands.opencode2_goal_worker import (
    _materialized_worker_path,
    handle_opencode2_goal_worker_command,
)
from loopx.control_plane.runtime.node_probe import (
    NodeProbe,
    NodeProbeOutcome,
)


@pytest.fixture(autouse=True)
def _isolated_worker_cache(tmp_path, monkeypatch):
    # Mocked process launches still materialize the real worker/cache files.
    # Keep those files out of later tests' detached working directories.
    for name in ("TMPDIR", "TEMP", "TMP"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))


class FakeProcess:
    """Minimal subprocess.Popen stand-in for CLI handler contract tests."""

    def __init__(self, stdout_text: str, rc: int, stderr_text: str = "") -> None:
        self._stdout = stdout_text
        self._rc = rc
        self.stderr = iter(stderr_text.splitlines(keepends=True))
        self.events: list[tuple[str, object]] = []

    def communicate(self) -> tuple[str, None]:
        return self._stdout, None

    @property
    def returncode(self) -> int:
        return self._rc

    def terminate(self) -> None:
        self.events.append(("terminate", None))

    def kill(self) -> None:
        self.events.append(("kill", None))

    def wait(self, timeout: float | None = None) -> int:
        self.events.append(("wait", timeout))
        return self._rc


def _worker_args(**overrides: object) -> argparse.Namespace:
    values: dict[str, object] = {
        "format": "json",
        "registry": None,
        "goal_id": "goal-cli-guard",
        "directory": tempfile.gettempdir(),
        "agent_id": None,
        "capability": [],
        "session_id": None,
        "task_body": "Task.",
        "max_turns": None,
        "max_duration_minutes": None,
        "force_resume": False,
        "state_dir": None,
    }
    values.update(overrides)
    return SimpleNamespace(**values)


def _run_handler(
    process: FakeProcess,
    monkeypatch: pytest.MonkeyPatch,
    *,
    args: argparse.Namespace | None = None,
) -> tuple[int, dict]:
    captured: list[dict] = []

    def printer(payload: dict, fmt: str, renderer) -> None:
        captured.append(payload)

    monkeypatch.setattr(
        "loopx.cli_commands.opencode2_goal_worker.subprocess.Popen",
        lambda *args, **kwargs: process,
    )
    code = handle_opencode2_goal_worker_command(
        args or _worker_args(), printer
    )
    return code, captured[0]


def test_empty_stdout_exit_zero_is_reported_as_failure(monkeypatch) -> None:
    code, payload = _run_handler(FakeProcess("", 0), monkeypatch)
    assert code == 1
    assert payload["ok"] is False
    assert payload["error_kind"] == "worker_result_missing"


def test_garbage_stdout_is_reported_as_failure(monkeypatch) -> None:
    code, payload = _run_handler(FakeProcess("not-json", 0), monkeypatch)
    assert code == 1
    assert payload["ok"] is False
    assert payload["error_kind"] == "worker_result_missing"
    assert "not-json" in str(payload.get("raw_stdout"))


def test_valid_worker_result_is_reported_as_success(monkeypatch) -> None:
    worker_stdout = json.dumps(
        {
            "version": 1,
            "operation": "opencode2_goal_worker",
            "ok": True,
            "result": {"kind": "standby"},
        }
    )
    code, payload = _run_handler(FakeProcess(worker_stdout, 0), monkeypatch)
    assert code == 0
    assert payload["ok"] is True
    assert payload["result"] == {"kind": "standby"}


def test_worker_reported_failure_keeps_ok_false(monkeypatch) -> None:
    worker_stdout = json.dumps(
        {
            "version": 1,
            "operation": "opencode2_goal_worker",
            "ok": False,
            "error": "boom",
        }
    )
    code, payload = _run_handler(FakeProcess(worker_stdout, 1), monkeypatch)
    assert code == 1
    assert payload["ok"] is False
    assert payload["error"] == "boom"


def test_api_worker_respects_invalid_explicit_node(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("LOOPX_NODE_BIN", str(tmp_path / "missing-node"))
    monkeypatch.setattr(
        "loopx.cli_commands.opencode2_goal_worker.subprocess.Popen",
        lambda *_a, **_kw: pytest.fail("the worker must not launch PATH node"),
    )
    captured = []
    code = handle_opencode2_goal_worker_command(
        _worker_args(), lambda payload, _fmt, _renderer: captured.append(payload),
    )
    assert code == 1
    assert captured[0]["error_kind"] == "node_unavailable"


def test_missing_node_is_reported_as_node_unavailable(monkeypatch) -> None:
    def raise_not_found(*args, **kwargs):
        raise FileNotFoundError("node")

    monkeypatch.setattr(
        "loopx.cli_commands.opencode2_goal_worker.subprocess.Popen",
        raise_not_found,
    )
    captured: list[dict] = []

    def printer(payload: dict, fmt: str, renderer) -> None:
        captured.append(payload)

    code = handle_opencode2_goal_worker_command(_worker_args(), printer)
    assert code == 1
    assert captured[0]["ok"] is False
    assert captured[0]["error_kind"] == "node_unavailable"


def test_worker_stderr_tail_uses_bounded_in_memory_deque_without_temp_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        tempfile,
        "mkstemp",
        lambda *_args, **_kwargs: pytest.fail("stderr draining must not create temp log files"),
    )
    stderr_lines = "".join(f"worker-line-{index:03d}\n" for index in range(200))
    worker_stdout = json.dumps(
        {
            "version": 1,
            "operation": "opencode2_goal_worker",
            "ok": True,
            "result": {"kind": "standby"},
        }
    )
    code, payload = _run_handler(
        FakeProcess(worker_stdout, 0, stderr_text=stderr_lines), monkeypatch
    )
    assert code == 0
    assert payload["ok"] is True
    tail = str(payload.get("worker_log_tail") or "")
    assert "worker-line-199" in tail
    assert "worker-line-000" not in tail


def test_oar_engine_uses_probe_node_typescript_flags_and_no_console_creationflags(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launched: list[tuple[list[str], dict[str, object]]] = []
    worker_stdout = json.dumps(
        {
            "version": 1,
            "operation": "opencode2_goal_worker",
            "ok": True,
            "result": {"kind": "completed"},
        }
    )

    def fake_popen(argv: list[str], **kwargs: object) -> FakeProcess:
        launched.append((list(argv), dict(kwargs)))
        return FakeProcess(worker_stdout, 0)

    monkeypatch.setattr(
        worker_mod,
        "probe_node",
        lambda: NodeProbe(
            NodeProbeOutcome.READY,
            "/custom/node24/bin/node",
            "24.21.0",
        ),
    )
    monkeypatch.setattr(
        worker_mod,
        "node_typescript_flags",
        lambda: ("--liftoff-only", "--no-wasm-tier-up", "--no-wasm-dynamic-tiering"),
    )
    monkeypatch.setattr(
        "loopx.extensions.process_runtime.no_console_creationflags",
        lambda: 0x08000000,
    )
    monkeypatch.setattr(worker_mod.subprocess, "Popen", fake_popen)

    captured: list[dict] = []
    code = handle_opencode2_goal_worker_command(
        _worker_args(engine="oar", runtime="codex"),
        lambda payload, _fmt, _r: captured.append(payload),
    )
    assert code == 0
    assert captured[0]["ok"] is True
    assert len(launched) == 1
    argv, kwargs = launched[0]
    assert argv[0] == "/custom/node24/bin/node"
    script_idx = next(i for i, part in enumerate(argv) if part.endswith("goal_worker.ts"))
    for flag in ("--liftoff-only", "--no-wasm-tier-up", "--no-wasm-dynamic-tiering"):
        assert flag in argv[:script_idx]
    assert kwargs["creationflags"] == 0x08000000


def test_oar_engine_rejects_node_below_minimum_version_before_spawn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        worker_mod,
        "probe_node",
        lambda: NodeProbe(
            NodeProbeOutcome.UNSUPPORTED,
            "/custom/node22/bin/node",
            "22.22.3",
        ),
    )
    monkeypatch.setattr(
        worker_mod.subprocess,
        "Popen",
        lambda *_args, **_kwargs: pytest.fail("Popen must not run when Node < 24.21.0"),
    )
    captured: list[dict] = []
    code = handle_opencode2_goal_worker_command(
        _worker_args(engine="oar"),
        lambda payload, _fmt, _r: captured.append(payload),
    )
    assert code == 1
    payload = captured[0]
    assert payload["ok"] is False
    assert payload["error_kind"] == "node_unavailable"
    assert payload["minimum_node_version"] == "24.21.0"
    assert payload["detected_node_version"] == "22.22.3"
    assert "24.21.0" in str(payload["reason"])
    assert "24.21.0" in str(payload.get("recommended_action") or "")


@pytest.mark.skipif(os.name == "nt", reason="POSIX uid and 0o700 permission check")
def test_materialized_worker_path_uses_uid_scoped_private_directory(tmp_path: Path) -> None:
    worker = _materialized_worker_path()
    assert worker.is_file()
    assert f"uid-{os.getuid()}" in worker.parent.name
    assert worker.parent.parent == tmp_path / "loopx"
    assert (worker.parent.stat().st_mode & 0o777) == 0o700
    assert (worker.stat().st_mode & 0o777) == 0o600

    # A symlink planted at the preferred private cache dir must never be followed.
    decoy = tmp_path / "decoy"
    decoy.mkdir()
    worker.unlink()
    worker.parent.rmdir()
    worker.parent.symlink_to(decoy)
    safe_worker = _materialized_worker_path()
    assert safe_worker.parent != worker.parent
    assert safe_worker.parent.resolve() != decoy.resolve()
    assert (safe_worker.parent.stat().st_mode & 0o777) == 0o700
    assert not list(decoy.iterdir())


def test_keyboard_interrupt_terminates_gracefully_before_kill_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _GracefulInterruptProc(FakeProcess):
        def communicate(self) -> tuple[str, None]:
            raise KeyboardInterrupt

    graceful = _GracefulInterruptProc("", 0)
    code, payload = _run_handler(graceful, monkeypatch)
    assert code == 130
    assert payload["ok"] is False
    assert payload["exit_code"] == 130
    assert graceful.events == [("terminate", None), ("wait", 5.0)]

    class _HungInterruptProc(FakeProcess):
        def __init__(self) -> None:
            super().__init__("", -9)
            self._waits = 0

        def communicate(self) -> tuple[str, None]:
            raise KeyboardInterrupt

        def wait(self, timeout: float | None = None) -> int:
            self.events.append(("wait", timeout))
            self._waits += 1
            if self._waits == 1:
                raise subprocess.TimeoutExpired("node", timeout or 5.0)
            return self._rc

    hung = _HungInterruptProc()
    code_hung, payload_hung = _run_handler(hung, monkeypatch)
    assert code_hung == 130
    assert payload_hung["ok"] is False
    assert hung.events == [
        ("terminate", None),
        ("wait", 5.0),
        ("kill", None),
        ("wait", None),
    ]
