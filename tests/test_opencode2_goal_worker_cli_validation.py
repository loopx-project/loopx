from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile

import pytest

from loopx.cli_commands import opencode2_goal_worker as worker_mod
from loopx.cli_commands.opencode2_goal_worker import (
    _GoalQuotaLoopbackBridge,
    handle_opencode2_goal_worker_command,
)
from loopx.control_plane.runtime.node_probe import NodeProbe, NodeProbeOutcome


@pytest.fixture(autouse=True)
def _isolated_worker_cache(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("TMPDIR", "TEMP", "TMP"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))


def _run_cli(
    *extra_args: str,
    cwd: Path,
    env: dict[str, str] | None = None,
    fmt: str = "json",
) -> subprocess.CompletedProcess[str]:
    cmd = [sys.executable, "-m", "loopx.entrypoint", "--format", fmt, *extra_args]
    run_env = os.environ.copy()
    if env:
        run_env.update(env)
    return subprocess.run(
        cmd,
        cwd=cwd,
        env=run_env,
        capture_output=True,
        text=True,
        timeout=30,
    )


class _FakeSuccessProc:
    returncode = 0

    def __init__(self) -> None:
        self.stderr = iter(())

    def communicate(self) -> tuple[str, None]:
        return (
            json.dumps(
                {
                    "version": 1,
                    "operation": "opencode2_goal_worker",
                    "ok": True,
                    "result": {"kind": "completed"},
                }
            ),
            None,
        )


def _worker_ns(default_directory: Path, **overrides: object) -> argparse.Namespace:
    values: dict[str, object] = {
        "format": "json",
        "registry": None,
        "goal_id": "goal-valid",
        "directory": str(default_directory),
        "agent_id": None,
        "capability": [],
        "session_id": None,
        "task_body": "Task.",
        "max_turns": None,
        "max_duration_minutes": None,
        "force_resume": False,
        "discard_uncertain_dispatch": False,
        "state_dir": None,
        "engine": "api",
        "runtime": None,
        "model": None,
        "reasoning_effort": None,
    }
    values.update(overrides)
    return argparse.Namespace(**values)


@pytest.mark.parametrize("bad_goal_id", ["", "   ", ".", "..", "../escape", "a/b", "a\\b"])
def test_cli_rejects_blank_and_traversal_goal_ids(tmp_path: Path, bad_goal_id: str) -> None:
    state_dir = tmp_path / "worker-state"
    proc = _run_cli(
        "opencode2-goal-worker",
        "--goal-id",
        bad_goal_id,
        "--directory",
        str(tmp_path),
        "--state-dir",
        str(state_dir),
        "--engine",
        "oar",
        cwd=tmp_path,
    )
    assert proc.returncode == 1
    assert proc.stderr == ""
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["error_kind"] == "invalid_argument"
    assert not state_dir.exists()


@pytest.mark.parametrize("engine", ["api", "oar"])
@pytest.mark.parametrize(
    ("flag", "value", "expected_fragment"),
    [
        ("--max-turns", "0", "--max-turns must be a positive integer"),
        ("--max-turns", "-3", "--max-turns must be a positive integer"),
        ("--max-duration-minutes", "0", "--max-duration-minutes must be a positive number"),
        ("--max-duration-minutes", "-1.5", "--max-duration-minutes must be a positive number"),
        ("--max-duration-minutes", "nan", "--max-duration-minutes must be a positive number"),
        ("--max-duration-minutes", "inf", "--max-duration-minutes must be a positive number"),
    ],
)
def test_cli_rejects_invalid_numeric_budgets_for_both_engines(
    tmp_path: Path,
    engine: str,
    flag: str,
    value: str,
    expected_fragment: str,
) -> None:
    state_dir = tmp_path / "worker-state"
    proc = _run_cli(
        "opencode2-goal-worker",
        "--goal-id",
        "goal-budget",
        "--directory",
        str(tmp_path),
        "--state-dir",
        str(state_dir),
        "--engine",
        engine,
        flag,
        value,
        cwd=tmp_path,
    )
    assert proc.returncode == 1
    assert proc.stderr == ""
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["error_kind"] == "invalid_argument"
    assert expected_fragment in str(payload["reason"])
    assert not state_dir.exists()


@pytest.mark.parametrize(
    "oar_only_args",
    [
        ["--runtime", "codex"],
        ["--runtime", ""],
        ["--model", "gpt-5"],
        ["--model", ""],
        ["--reasoning-effort", "high"],
        ["--reasoning-effort", ""],
        ["--discard-uncertain-dispatch"],
    ],
)
def test_cli_rejects_oar_only_flags_under_api_engine(
    tmp_path: Path, oar_only_args: list[str]
) -> None:
    proc = _run_cli(
        "opencode2-goal-worker",
        "--goal-id",
        "goal-api",
        "--directory",
        str(tmp_path),
        "--engine",
        "api",
        *oar_only_args,
        cwd=tmp_path,
    )
    assert proc.returncode == 1
    assert proc.stderr == ""
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["error_kind"] == "invalid_argument"
    assert "--engine oar" in str(payload["reason"])


@pytest.mark.parametrize(
    ("engine", "extra_args"),
    [
        ("api", ["--agent-id", ""]),
        ("api", ["--agent-id", "   "]),
        ("api", ["--session-id", ""]),
        ("api", ["--session-id", "   "]),
        ("api", ["--task-body", ""]),
        ("api", ["--task-body", "   "]),
        ("api", ["--capability", ""]),
        ("api", ["--capability", "   "]),
        ("oar", ["--runtime", ""]),
        ("oar", ["--runtime", "   "]),
        ("oar", ["--model", ""]),
        ("oar", ["--model", "   "]),
        ("oar", ["--reasoning-effort", ""]),
        ("oar", ["--reasoning-effort", "   "]),
    ],
)
def test_cli_rejects_blank_optional_text_flags(
    tmp_path: Path, engine: str, extra_args: list[str]
) -> None:
    proc = _run_cli(
        "opencode2-goal-worker",
        "--goal-id",
        "goal-blank-opt",
        "--directory",
        str(tmp_path),
        "--engine",
        engine,
        *extra_args,
        cwd=tmp_path,
    )
    assert proc.returncode == 1
    assert proc.stderr == ""
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["error_kind"] == "invalid_argument"


def test_cli_rejects_invalid_directory_targets_without_spawning_or_leaking_paths(
    tmp_path: Path,
) -> None:
    regular_file = tmp_path / "not-a-dir.txt"
    regular_file.write_text("hello", encoding="utf-8")
    missing_dir = tmp_path / "missing-project"
    state_dir = tmp_path / "state-out"

    targets: list[str] = ["", "   ", str(missing_dir), str(regular_file)]
    if os.name != "nt":
        broken_link = tmp_path / "broken-dir-link"
        broken_link.symlink_to(tmp_path / "nowhere")
        file_link = tmp_path / "file-link"
        file_link.symlink_to(regular_file)
        targets.extend([str(broken_link), str(file_link)])

    for bad_dir in targets:
        proc = _run_cli(
            "opencode2-goal-worker",
            "--goal-id",
            "goal-bad-dir",
            "--directory",
            bad_dir,
            "--state-dir",
            str(state_dir),
            "--engine",
            "oar",
            cwd=tmp_path,
        )
        assert proc.returncode == 1, bad_dir
        assert proc.stderr == "", bad_dir
        payload = json.loads(proc.stdout)
        assert payload["ok"] is False
        assert payload["error_kind"] == "invalid_argument"
        assert str(tmp_path) not in str(payload["reason"])
        assert not state_dir.exists()


def test_cli_rejects_invalid_state_dir_and_registry_targets(tmp_path: Path) -> None:
    regular_file = tmp_path / "existing-file"
    regular_file.write_text("x", encoding="utf-8")
    existing_dir = tmp_path / "existing-dir"
    existing_dir.mkdir()

    bad_state_dirs: list[str] = ["", "   ", str(regular_file), str(regular_file / "child")]
    bad_registries: list[str] = ["", "   ", str(existing_dir), str(regular_file / "reg.json")]

    if os.name != "nt":
        broken_link = tmp_path / "broken-link"
        broken_link.symlink_to(tmp_path / "missing-target")
        file_link = tmp_path / "file-link"
        file_link.symlink_to(regular_file)
        dir_link = tmp_path / "dir-link"
        dir_link.symlink_to(existing_dir)
        bad_state_dirs.extend(
            [str(broken_link), str(file_link), str(broken_link / "child"), str(file_link / "child")]
        )
        bad_registries.extend(
            [str(broken_link), str(dir_link), str(broken_link / "reg.json"), str(file_link / "reg.json")]
        )

    for bad_state in bad_state_dirs:
        proc = _run_cli(
            "opencode2-goal-worker",
            "--goal-id",
            "goal-bad-state",
            "--directory",
            str(tmp_path),
            "--state-dir",
            bad_state,
            cwd=tmp_path,
        )
        assert proc.returncode == 1, bad_state
        assert proc.stderr == ""
        payload = json.loads(proc.stdout)
        assert payload["ok"] is False
        assert payload["error_kind"] == "invalid_argument"
        assert str(tmp_path) not in str(payload["reason"])

    for bad_reg in bad_registries:
        proc = _run_cli(
            "--registry",
            bad_reg,
            "opencode2-goal-worker",
            "--goal-id",
            "goal-bad-reg",
            "--directory",
            str(tmp_path),
            cwd=tmp_path,
        )
        assert proc.returncode == 1, bad_reg
        assert proc.stderr == ""
        payload = json.loads(proc.stdout)
        assert payload["ok"] is False
        assert payload["error_kind"] == "invalid_argument"
        assert str(tmp_path) not in str(payload["reason"])


@pytest.mark.skipif(os.name == "nt", reason="POSIX ~user expansion failure check")
@pytest.mark.parametrize(
    "cli_args",
    [
        ["opencode2-goal-worker", "--goal-id", "g1", "--directory", "~loopx_no_such_user_xyz/proj"],
        ["opencode2-goal-worker", "--goal-id", "g1", "--directory", ".", "--state-dir", "~loopx_no_such_user_xyz/state"],
        ["--registry", "~loopx_no_such_user_xyz/reg.json", "opencode2-goal-worker", "--goal-id", "g1", "--directory", "."],
    ],
)
def test_cli_rejects_unresolvable_tilde_user_without_traceback(
    tmp_path: Path, cli_args: list[str]
) -> None:
    proc = _run_cli(*cli_args, cwd=tmp_path)
    assert proc.returncode == 1
    assert proc.stderr == ""
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert payload["error_kind"] == "invalid_argument"
    assert "home directory" in str(payload["reason"])


def test_cli_markdown_error_renders_error_kind_and_reason(tmp_path: Path) -> None:
    proc = _run_cli(
        "opencode2-goal-worker",
        "--goal-id",
        "   ",
        "--directory",
        str(tmp_path),
        cwd=tmp_path,
        fmt="markdown",
    )
    assert proc.returncode == 1
    assert proc.stderr == ""
    assert "invalid_argument" in proc.stdout
    assert "goal id is required" in proc.stdout


def test_validation_fails_before_node_probe_materialization_bridge_and_popen(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        worker_mod,
        "probe_node",
        lambda *_a, **_kw: pytest.fail("probe_node must not run for invalid arguments"),
    )
    monkeypatch.setattr(
        worker_mod,
        "_materialized_worker_path",
        lambda *_a, **_kw: pytest.fail("_materialized_worker_path must not run for invalid arguments"),
    )
    monkeypatch.setattr(
        worker_mod,
        "_GoalQuotaLoopbackBridge",
        lambda *_a, **_kw: pytest.fail("_GoalQuotaLoopbackBridge must not start for invalid arguments"),
    )
    monkeypatch.setattr(
        "loopx.cli_commands.opencode2_goal_worker.subprocess.Popen",
        lambda *_a, **_kw: pytest.fail("Popen must not run for invalid arguments"),
    )

    for overrides in (
        {"goal_id": "bad\x00id"},
        {"directory": f"{tmp_path}\x00x"},
        {"state_dir": f"{tmp_path}\x00s"},
        {"registry": f"{tmp_path}\x00r"},
        {"agent_id": "bad\x00agent"},
        {"engine": "oar", "max_turns": True},
        {"engine": "oar", "max_duration_minutes": False},
        {"engine": "unknown"},
    ):
        captured: list[dict[str, object]] = []
        rc = handle_opencode2_goal_worker_command(
            _worker_ns(tmp_path, **overrides),
            lambda payload, _fmt, _r: captured.append(payload),
        )
        assert rc == 1, overrides
        assert captured[0]["ok"] is False
        assert captured[0]["error_kind"] == "invalid_argument"


def test_positive_paths_preserve_trailing_spaces_expand_home_and_accept_valid_symlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_home = tmp_path / "home"
    home_proj = fake_home / "proj "
    home_proj.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(fake_home))
    if os.name == "nt":
        monkeypatch.setenv("USERPROFILE", str(fake_home))

    launched: list[list[str]] = []
    monkeypatch.setattr(
        worker_mod,
        "probe_node",
        lambda: NodeProbe(NodeProbeOutcome.READY, "/fake/node", "24.21.0"),
    )
    def _fake_popen(argv: list[str], **_kw: object) -> _FakeSuccessProc:
        launched.append(list(argv))
        return _FakeSuccessProc()

    monkeypatch.setattr(
        "loopx.cli_commands.opencode2_goal_worker.subprocess.Popen",
        _fake_popen,
    )
    monkeypatch.setenv("LOOPX_BIN", "fake-loopx")

    captured: list[dict[str, object]] = []
    rc = handle_opencode2_goal_worker_command(
        _worker_ns(
            home_proj,
            engine="oar",
            directory="~/proj ",
            state_dir="~/state ",
            registry="~/reg .json",
            task_body="  Keep exact spacing.\n",
        ),
        lambda payload, _fmt, _r: captured.append(payload),
    )
    assert rc == 0, captured
    assert captured[0]["ok"] is True
    argv = launched[-1]
    assert argv[argv.index("--directory") + 1] == str(home_proj)
    assert argv[argv.index("--state-dir") + 1] == str(fake_home / "state ")
    assert argv[argv.index("--registry") + 1] == str(fake_home / "reg .json")
    assert argv[argv.index("--task-body") + 1] == "  Keep exact spacing.\n"

    if os.name != "nt":
        real_dir = tmp_path / "real-dir"
        real_dir.mkdir()
        valid_link = tmp_path / "valid-link"
        valid_link.symlink_to(real_dir)
        captured.clear()
        rc_sym = handle_opencode2_goal_worker_command(
            _worker_ns(
                valid_link,
                engine="oar",
                directory=str(valid_link),
                state_dir=str(valid_link / "new-state"),
                registry=str(valid_link / "reg.json"),
            ),
            lambda payload, _fmt, _r: captured.append(payload),
        )
        assert rc_sym == 0, captured
        assert captured[0]["ok"] is True


def test_loopback_quota_bridge_rejects_blank_directory_registry_and_agent_id(
    tmp_path: Path,
) -> None:
    calls: list[dict[str, object]] = []

    def _evaluator(**kwargs: object) -> dict[str, object]:
        calls.append(dict(kwargs))
        return {"ok": True, "should_run": False}

    with _GoalQuotaLoopbackBridge(expected_goal_id="g1", evaluator=_evaluator) as bridge:
        for bad_field in (
            {"directory": ""},
            {"directory": "   "},
            {"registry_path": ""},
            {"registry_path": "   "},
            {"agent_id": ""},
            {"agent_id": "   "},
        ):
            with socket.create_connection(("127.0.0.1", bridge.port), timeout=5.0) as sock:
                req = {
                    "request_id": "req-bad",
                    "token": bridge.token,
                    "goal_id": "g1",
                    "keep_alive": False,
                    **bad_field,
                }
                sock.sendall((json.dumps(req) + "\n").encode("utf-8"))
                reply = json.loads(sock.makefile("r", encoding="utf-8").readline())
                assert reply["ok"] is False, bad_field
                assert reply["error"]["code"] == "invalid_request", bad_field

        assert calls == []

        spaced_dir = str(tmp_path / "dir ")
        with socket.create_connection(("127.0.0.1", bridge.port), timeout=5.0) as sock:
            req = {
                "request_id": "req-ok",
                "token": bridge.token,
                "goal_id": "g1",
                "directory": spaced_dir,
                "agent_id": None,
                "registry_path": None,
                "keep_alive": False,
            }
            sock.sendall((json.dumps(req) + "\n").encode("utf-8"))
            reply = json.loads(sock.makefile("r", encoding="utf-8").readline())
            assert reply["ok"] is True
        assert len(calls) == 1
        assert calls[0]["directory"] == spaced_dir
