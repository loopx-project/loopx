from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from typing import Any

import pytest

from loopx.cli_commands import workbench as wb_cmd


def _isolated_env(home: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env.pop("HOMEDRIVE", None)
    env.pop("HOMEPATH", None)
    env["LOOPX_USAGE_PING"] = "0"
    return env


def _run_cli(
    *args: str,
    cwd: Path,
    module: str = "loopx.entrypoint",
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", module, *args],
        cwd=cwd,
        env=env or {**os.environ, "LOOPX_USAGE_PING": "0"},
        capture_output=True,
        text=True,
        timeout=30,
    )


def _invoke_handler(
    monkeypatch: pytest.MonkeyPatch,
    *,
    action: str = "start",
    state_dir: str | None = None,
    runtime_root: str | None = None,
    workbench_registry: str | None = None,
    explicit_registry: str | Path | None = None,
    workdir: list[str] | None = None,
    workbench_dir: str | None = None,
    env_file: str | None = None,
    port: int | None = None,
    with_core: bool = False,
    core_port: int | None = None,
) -> tuple[int, dict[str, Any], list[dict[str, Any]]]:
    captured_requests: list[dict[str, Any]] = []
    printed: list[dict[str, Any]] = []

    def _fake_run(cmd: Any, *, input: str, **_kwargs: Any) -> Any:
        captured_requests.append(json.loads(input))
        return SimpleNamespace(
            returncode=0,
            stdout=json.dumps({"ok": True, "state": "stopped"}),
        )

    monkeypatch.setattr(
        wb_cmd,
        "probe_node",
        lambda: SimpleNamespace(ready=True, executable="node", version="24.21.0"),
    )
    monkeypatch.setattr(subprocess, "run", _fake_run)
    args = SimpleNamespace(
        workbench_action=action,
        state_dir=state_dir,
        runtime_root=runtime_root,
        workbench_registry=workbench_registry,
        workdir=workdir,
        workbench_dir=workbench_dir,
        env_file=env_file,
        port=port,
        with_core=with_core,
        core_port=core_port,
        force=False,
        autostart=False,
        disable_autostart=False,
    )
    code = wb_cmd.handle_workbench_command(
        args,  # type: ignore[arg-type]
        print_payload=lambda payload, _fmt, _render: printed.append(payload),
        output_format=lambda _args: "json",
        explicit_registry=explicit_registry,
    )
    assert len(printed) == 1
    return code, printed[0], captured_requests


@pytest.mark.parametrize("action", ["status", "stop", "start"])
@pytest.mark.parametrize("bad_state_dir", ["", "   ", "bad\nstate"])
@pytest.mark.parametrize("module", ["loopx.entrypoint", "loopx.cli"])
def test_cli_rejects_blank_and_control_state_dir_without_touching_default_daemon(
    tmp_path: Path, action: str, bad_state_dir: str, module: str
) -> None:
    proc = _run_cli(
        "--format",
        "json",
        "workbench",
        action,
        "--state-dir",
        bad_state_dir,
        cwd=tmp_path,
        module=module,
    )
    assert proc.returncode == 1
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert "--state-dir" in payload["error"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX ~user expansion behavior")
@pytest.mark.parametrize(
    ("argv", "expected_flag"),
    [
        (["workbench", "status", "--state-dir", "~loopx-missing-user-xyz/state"], "--state-dir"),
        (["workbench", "stop", "--state-dir", "~loopx-missing-user-xyz/state"], "--state-dir"),
        (["workbench", "start", "--workdir", "~loopx-missing-user-xyz/proj"], "--workdir"),
        (["workbench", "start", "--registry", "~loopx-missing-user-xyz/reg.json"], "--registry"),
        (["workbench", "start", "--workbench-dir", "~loopx-missing-user-xyz/wb"], "--workbench-dir"),
        (["workbench", "start", "--env-file", "~loopx-missing-user-xyz/.env"], "--env-file"),
        (
            ["--runtime-root", "~loopx-missing-user-xyz/rt", "workbench", "start"],
            "--runtime-root",
        ),
    ],
)
def test_cli_rejects_unknown_tilde_user_paths_without_traceback(
    tmp_path: Path, argv: list[str], expected_flag: str
) -> None:
    proc = _run_cli("--format", "json", *argv, cwd=tmp_path)
    assert proc.returncode == 1
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert expected_flag in payload["error"]
    assert "home directory" in payload["error"]
    assert "loopx-missing-user-xyz" not in payload["error"]


@pytest.mark.parametrize("bad_port", [-1, 0, 65536, 99999])
@pytest.mark.parametrize("flag", ["--port", "--core-port"])
def test_cli_rejects_out_of_range_ports_before_spawning_node(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flag: str, bad_port: int
) -> None:
    kwargs: dict[str, Any] = {"state_dir": str(tmp_path / "state")}
    if flag == "--port":
        kwargs["port"] = bad_port
    else:
        kwargs["core_port"] = bad_port
    code, payload, requests = _invoke_handler(monkeypatch, action="start", **kwargs)
    assert code == 1
    assert payload["ok"] is False
    assert f"{flag} must be an integer between 1 and 65535" in payload["error"]
    assert requests == []


def test_blank_and_invalid_targets_rejected_without_spawning_node(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    regular_file = tmp_path / "plain.txt"
    regular_file.write_text("hello", encoding="utf-8")
    existing_dir = tmp_path / "dir"
    existing_dir.mkdir()
    valid_reg = tmp_path / "reg.json"
    valid_reg.write_text("{}", encoding="utf-8")

    # Explicit blank --registry must NOT fall back to explicit_registry.
    code, payload, requests = _invoke_handler(
        monkeypatch,
        action="start",
        state_dir=str(tmp_path / "state"),
        workbench_registry="",
        explicit_registry=valid_reg,
    )
    assert code == 1 and payload["ok"] is False and requests == []
    assert "--registry" in payload["error"]

    # Directory passed as --registry or --env-file.
    file_target_cases: list[tuple[dict[str, Any], str]] = [
        ({"workbench_registry": str(existing_dir)}, "--registry"),
        ({"env_file": str(existing_dir)}, "--env-file"),
    ]
    for extra, flag in file_target_cases:
        code, payload, requests = _invoke_handler(
            monkeypatch,
            action="start",
            state_dir=str(tmp_path / "state"),
            **extra,
        )
        assert code == 1 and payload["ok"] is False and requests == []
        assert f"{flag} must be a regular file" in payload["error"]
        assert str(tmp_path) not in payload["error"]

    # Regular file passed as directory targets or parent directory.
    dir_target_cases: list[tuple[str, str]] = [
        ("state_dir", "--state-dir"),
        ("runtime_root", "--runtime-root"),
        ("workbench_dir", "--workbench-dir"),
    ]
    for key, flag in dir_target_cases:
        extra_file: dict[str, Any] = {key: str(regular_file)}
        code, payload, requests = _invoke_handler(
            monkeypatch, action="start", **extra_file
        )
        assert code == 1 and payload["ok"] is False and requests == []
        assert f"{flag} must be a directory" in payload["error"]

        extra_child: dict[str, Any] = {key: str(regular_file / "child")}
        code, payload, requests = _invoke_handler(
            monkeypatch, action="start", **extra_child
        )
        assert code == 1 and payload["ok"] is False and requests == []
        assert f"{flag} parent path must be a directory" in payload["error"]

    code, payload, requests = _invoke_handler(
        monkeypatch,
        action="start",
        state_dir=str(tmp_path / "state"),
        workdir=[str(regular_file)],
    )
    assert code == 1 and payload["ok"] is False and requests == []
    assert "--workdir must be a directory" in payload["error"]

    # Blank --runtime-root / --workbench-dir / --env-file / --workdir.
    for kwargs, expected in (
        ({"runtime_root": "   "}, "--runtime-root"),
        ({"workbench_dir": ""}, "--workbench-dir"),
        ({"env_file": "   "}, "--env-file"),
        ({"workdir": ["   "]}, "--workdir"),
    ):
        code, payload, requests = _invoke_handler(
            monkeypatch, action="start", state_dir=str(tmp_path / "state"), **kwargs
        )
        assert code == 1 and payload["ok"] is False and requests == []
        assert expected in payload["error"]

    if os.name != "nt":
        broken = tmp_path / "broken-link"
        broken.symlink_to(tmp_path / "missing-target")
        fifo = tmp_path / "pipe.fifo"
        os.mkfifo(fifo)
        for kwargs in (
            {"state_dir": str(broken)},
            {"state_dir": str(broken / "sub")},
            {"env_file": str(broken)},
            {"env_file": str(fifo)},
            {"workbench_registry": str(fifo)},
            {"workdir": [str(broken)]},
        ):
            code, payload, requests = _invoke_handler(
                monkeypatch, action="start", **kwargs
            )
            assert code == 1 and payload["ok"] is False and requests == []


def test_positive_controls_expand_tilde_and_preserve_symlinks_and_trailing_spaces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "isolated-home"
    home.mkdir()
    (home / "wb-dir").mkdir()
    (home / "proj").mkdir()
    (home / "reg.json").write_text("{}", encoding="utf-8")
    (home / "wb.env").write_text("", encoding="utf-8")

    # End-to-end CLI status with ~/state expands into isolated home and does not create it.
    proc = _run_cli(
        "--format",
        "json",
        "workbench",
        "status",
        "--state-dir",
        "~/wb-absent",
        cwd=tmp_path,
        env=_isolated_env(home),
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    status_payload = json.loads(proc.stdout)
    assert status_payload["ok"] is True
    assert status_payload["state"] == "stopped"
    assert Path(status_payload["state_dir"]).resolve() == (home / "wb-absent").resolve()
    assert not (home / "wb-absent").exists()

    # Handler request expansion for ~/ paths + valid ports.
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.delenv("HOMEDRIVE", raising=False)
    monkeypatch.delenv("HOMEPATH", raising=False)
    code, payload, requests = _invoke_handler(
        monkeypatch,
        action="start",
        state_dir="~/wb-state",
        workbench_dir="~/wb-dir",
        workdir=["~/proj"],
        workbench_registry="~/reg.json",
        env_file="~/wb.env",
        port=8796,
        core_port=8767,
    )
    assert code == 0 and payload["ok"] is True and len(requests) == 1
    req = requests[0]
    assert Path(req["stateDir"]) == home / "wb-state"
    assert Path(req["appDir"]) == home / "wb-dir"
    assert Path(req["envFile"]) == home / "wb.env"
    assert Path(req["registry"]) == (home / "reg.json").resolve()
    assert req["workdirs"] == [str((home / "proj").resolve())]
    assert req["port"] == 8796 and req["corePort"] == 8767

    if os.name != "nt":
        spaced_dir = tmp_path / "wb-space "
        spaced_dir.mkdir()
        linked_dir = tmp_path / "wb-link"
        linked_dir.symlink_to(spaced_dir)
        code, payload, requests = _invoke_handler(
            monkeypatch,
            action="status",
            state_dir=str(spaced_dir),
        )
        assert code == 0 and payload["ok"] is True
        assert requests[0]["stateDir"] == str(spaced_dir)

        code, payload, requests = _invoke_handler(
            monkeypatch,
            action="status",
            state_dir=str(linked_dir),
        )
        assert code == 0 and payload["ok"] is True
        assert requests[0]["stateDir"] == str(linked_dir)
