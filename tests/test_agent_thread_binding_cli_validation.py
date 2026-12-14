from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from loopx.hosts.agy.hooks_sync import merge_antigravity_hooks_json

REPO_ROOT = Path(__file__).resolve().parents[1]


def _isolated_env(home: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env.pop("HOMEDRIVE", None)
    env.pop("HOMEPATH", None)
    env["PYTHONPATH"] = str(REPO_ROOT)
    return env


def _run_module(
    module: str,
    args: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
    timeout: float = 10.0,
) -> subprocess.CompletedProcess[str]:
    run_env = dict(os.environ) if env is None else dict(env)
    run_env.setdefault("PYTHONPATH", str(REPO_ROOT))
    return subprocess.run(
        [sys.executable, "-m", module, *args],
        cwd=str(cwd),
        env=run_env,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _setup_registries(tmp_path: Path) -> tuple[Path, Path, Path]:
    project = tmp_path / "project"
    source_reg = project / ".loopx" / "registry.json"
    source_reg.parent.mkdir(parents=True, exist_ok=True)
    (project / "ACTIVE_GOAL_STATE.md").write_text("# Active Goal State\n", encoding="utf-8")
    runtime = tmp_path / "runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    source_reg.write_text(
        json.dumps(
            {
                "schema_version": "loopx_registry_v0",
                "common_runtime_root": str(runtime),
                "goals": [
                    {
                        "id": "goal-bind-1",
                        "repo": str(project),
                        "state_file": "ACTIVE_GOAL_STATE.md",
                        "coordination": {"registered_agents": ["agent-bind-1"]},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    global_reg = runtime / "registry.global.json"
    global_reg.write_text(
        json.dumps(
            {
                "schema_version": "loopx_global_registry_v0",
                "common_runtime_root": str(runtime),
                "goals": [
                    {
                        "id": "goal-bind-1",
                        "repo": str(project),
                        "state_file": "ACTIVE_GOAL_STATE.md",
                        "source_registry": str(source_reg),
                        "coordination": {"registered_agents": ["agent-bind-1"]},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return runtime, source_reg, global_reg


@pytest.mark.parametrize("module", ["loopx.cli", "loopx.entrypoint"])
def test_bind_and_unbind_reject_orphan_blank_invalid_flags_with_zero_partial_writes(
    tmp_path: Path, module: str
) -> None:
    runtime, source_reg, global_reg = _setup_registries(tmp_path)
    source_before = source_reg.read_bytes()
    global_before = global_reg.read_bytes()
    regular_file = tmp_path / "not-a-dir"
    regular_file.write_text("x", encoding="utf-8")
    home = tmp_path / "isolated-home"
    home.mkdir()

    base_bind = [
        "--runtime-root", str(runtime), "--format", "json",
        "bind-agent-thread", "--goal-id", "goal-bind-1", "--agent-id", "agent-bind-1",
        "--thread-id", "thread-1", "--execute",
    ]
    cases = [
        (["--host-surface", "codex-app", "--agy-home", str(tmp_path / "agy")], "--agy-home requires --with-agy-hooks"),
        (["--host-surface", "codex-app", "--launch-agents-dir", str(tmp_path / "la")], "--launch-agents-dir requires --with-agy-watchdog"),
        (["--host-surface", "codex-app", "--watchdog-state-dir", str(tmp_path / "ws")], "--watchdog-state-dir requires --with-agy-watchdog"),
        (["--host-surface", "codex-app", "--watchdog-interval-seconds", "30"], "--watchdog-interval-seconds requires --with-agy-watchdog"),
        (["--host-surface", "codex-app", "--watchdog-long-idle-seconds", "300"], "--watchdog-long-idle-seconds requires --with-agy-watchdog"),
        (["--host-surface", "codex-app", "--watchdog-cooldown-seconds", "60"], "--watchdog-cooldown-seconds requires --with-agy-watchdog"),
        (["--host-surface", "codex-app", "--no-load"], "--no-load requires --with-agy-watchdog"),
        (["--host-surface", "codex-app", "--cli-bin", "loopx"], "--cli-bin requires --with-agy-hooks or --with-agy-watchdog"),
        (["--host-surface", "antigravity-app", "--with-agy-hooks", "--agy-home", ""], "--agy-home must be a non-empty path"),
        (["--host-surface", "antigravity-app", "--with-agy-hooks", "--agy-home", "   "], "--agy-home must be a non-empty path"),
        (["--host-surface", "antigravity-app", "--with-agy-hooks", "--agy-home", str(regular_file)], "--agy-home must be a directory"),
        (["--host-surface", "antigravity-app", "--with-agy-hooks", "--agy-home", str(regular_file / "child")], "--agy-home parent path must be a directory"),
        (["--host-surface", "antigravity-app", "--with-agy-hooks", "--cli-bin", "   "], "--cli-bin must be a non-empty executable"),
        (["--host-surface", "antigravity-app", "--with-agy-watchdog", "--launch-agents-dir", ""], "--launch-agents-dir must be a non-empty path"),
        (["--host-surface", "antigravity-app", "--with-agy-watchdog", "--watchdog-state-dir", "   "], "--watchdog-state-dir must be a non-empty path"),
        (["--host-surface", "antigravity-app", "--with-agy-watchdog", "--launch-agents-dir", str(regular_file)], "--launch-agents-dir must be a directory"),
        (["--host-surface", "antigravity-app", "--with-agy-watchdog", "--watchdog-interval-seconds", "0"], "--watchdog-interval-seconds must be a positive integer"),
        (["--host-surface", "antigravity-app", "--with-agy-watchdog", "--watchdog-long-idle-seconds", "-5"], "--watchdog-long-idle-seconds must be a positive integer"),
        (["--host-surface", "antigravity-app", "--with-agy-watchdog", "--watchdog-cooldown-seconds", "0"], "--watchdog-cooldown-seconds must be a positive integer"),
    ]
    for extra, expected in cases:
        completed = _run_module(
            module, [*base_bind, *extra], cwd=tmp_path, env=_isolated_env(home)
        )
        assert completed.returncode == 1, f"{extra} -> {completed.stderr or completed.stdout}"
        assert "Traceback" not in completed.stderr
        payload = json.loads(completed.stdout)
        assert payload["ok"] is False and payload["written"] is False
        assert expected in payload["error"]

    # Zero partial writes to source registry, global registry, or isolated real HOME!
    assert source_reg.read_bytes() == source_before
    assert global_reg.read_bytes() == global_before
    assert not (home / ".gemini").exists()

    # Blank identifiers fail closed cleanly on bind, unbind, and register-agent.
    for argv, expected in (
        (["--runtime-root", str(runtime), "--format", "json", "bind-agent-thread", "--goal-id", "   ", "--agent-id", "agent-bind-1", "--host-surface", "codex-app", "--thread-id", "t1"], "--goal-id must be a non-empty string"),
        (["--runtime-root", str(runtime), "--format", "json", "unbind-agent-thread", "--goal-id", "goal-bind-1", "--agent-id", "   ", "--host-surface", "codex-app", "--thread-id", "t1"], "--agent-id must be a non-empty string"),
        (["--runtime-root", str(runtime), "--format", "json", "unbind-agent-thread", "--goal-id", "goal-bind-1", "--agent-id", "agent-bind-1", "--host-surface", "codex-app", "--thread-id", "   "], "--thread-id must be a non-empty string"),
        (["--runtime-root", str(runtime), "--format", "json", "register-agent", "--goal-id", "   ", "--agent-id", "agent-2"], "--goal-id must be a non-empty string"),
    ):
        completed = _run_module(module, argv, cwd=tmp_path, env=_isolated_env(home))
        assert completed.returncode == 1, f"{argv} -> {completed.stderr or completed.stdout}"
        assert expected in json.loads(completed.stdout)["error"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX ~user, symlinks, and FIFO")
def test_tilde_user_broken_symlink_and_fifo_hooks_fail_closed(tmp_path: Path) -> None:
    runtime, source_reg, global_reg = _setup_registries(tmp_path)
    source_before = source_reg.read_bytes()
    broken = tmp_path / "broken-dir"
    broken.symlink_to(tmp_path / "missing-dir")

    cases = [
        ["--runtime-root", str(runtime), "--format", "json", "bind-agent-thread", "--goal-id", "goal-bind-1", "--agent-id", "agent-bind-1", "--host-surface", "antigravity-app", "--thread-id", "t1", "--with-agy-hooks", "--agy-home", "~unknown_loopx_user_xyz/agy", "--execute"],
        ["--runtime-root", str(runtime), "--format", "json", "bind-agent-thread", "--goal-id", "goal-bind-1", "--agent-id", "agent-bind-1", "--host-surface", "antigravity-app", "--thread-id", "t1", "--with-agy-hooks", "--agy-home", str(broken), "--execute"],
        ["--runtime-root", str(runtime), "--format", "json", "bind-agent-thread", "--goal-id", "goal-bind-1", "--agent-id", "agent-bind-1", "--host-surface", "antigravity-app", "--thread-id", "t1", "--with-agy-watchdog", "--launch-agents-dir", "~unknown_loopx_user_xyz/la", "--execute"],
        ["--runtime-root", str(runtime), "--format", "json", "unbind-agent-thread", "--goal-id", "goal-bind-1", "--agent-id", "agent-bind-1", "--host-surface", "antigravity-app", "--thread-id", "t1", "--with-agy-hooks", "--cli-bin", "~unknown_loopx_user_xyz/bin/loopx", "--execute"],
    ]
    for argv in cases:
        completed = _run_module("loopx.entrypoint", argv, cwd=tmp_path)
        assert completed.returncode == 1, f"{argv} -> {completed.stderr or completed.stdout}"
        assert "Traceback" not in completed.stderr
        assert json.loads(completed.stdout)["ok"] is False
    assert source_reg.read_bytes() == source_before

    # FIFO hooks.json returns blocked_invalid_antigravity_hooks_json without hanging.
    fifo = tmp_path / "hooks.json"
    os.mkfifo(fifo)
    status = merge_antigravity_hooks_json(
        config_path=fifo,
        marker_path=tmp_path / "marker.json",
        marker_schema_version="test_v0",
        uninstall=False,
        execute=False,
        goal_id="goal-bind-1",
        agent_id="agent-bind-1",
        conversation_id="t1",
        resolve_local_executable=False,
    )
    assert status == "blocked_invalid_antigravity_hooks_json"


def test_tilde_home_expansion_and_trailing_spaces_work_for_agy_home(tmp_path: Path) -> None:
    runtime, _, _ = _setup_registries(tmp_path)
    home = tmp_path / "isolated-home"
    agy_dir = home / "agy cfg "
    agy_dir.mkdir(parents=True)

    completed = _run_module(
        "loopx.entrypoint",
        [
            "--runtime-root", str(runtime), "--format", "json",
            "bind-agent-thread", "--goal-id", "goal-bind-1", "--agent-id", "agent-bind-1",
            "--host-surface", "antigravity-app", "--thread-id", "thread-tilde",
            "--with-agy-hooks", "--agy-home", "~/agy cfg ",
        ],
        cwd=tmp_path,
        env=_isolated_env(home),
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout
    payload = json.loads(completed.stdout)
    assert payload["ok"] is True
    assert payload["antigravity_hooks"]["path"] == str(agy_dir / "hooks.json")
    assert payload["antigravity_hooks"]["status"] == "would_write"
