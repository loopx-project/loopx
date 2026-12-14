from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from loopx.cli_commands import explore_turn_context as mod


def _run_cli(
    *argv: str,
    cwd: Path,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    return subprocess.run(
        [sys.executable, "-m", "loopx.entrypoint", *argv],
        cwd=str(cwd),
        env=merged_env,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )


def _write_registered_goal(tmp_path: Path, *, runtime_root: Path | None = None) -> tuple[Path, Path]:
    rt = runtime_root if runtime_root is not None else tmp_path / "runtime"
    state = tmp_path / "ACTIVE_GOAL_STATE.md"
    state.write_text("---\nstatus: active\n---\n# Goal\n", encoding="utf-8")
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "common_runtime_root": str(rt),
                "goals": [
                    {
                        "id": "g1",
                        "domain": "engineering",
                        "repo": str(tmp_path),
                        "state_file": str(state),
                        "coordination": {"registered_agents": ["a1"]},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return registry, rt


def _run_turn_context_json(
    tmp_path: Path,
    *argv: str,
    registry: Path | None = None,
    runtime_root: str | None = None,
    env: dict[str, str] | None = None,
) -> tuple[int, dict[str, object]]:
    cmd: list[str] = ["--format", "json"]
    if registry is not None:
        cmd.extend(["--registry", str(registry)])
    if runtime_root is not None:
        cmd.extend(["--runtime-root", runtime_root])
    cmd.extend(["explore", "turn-context", *argv])
    proc = _run_cli(*cmd, cwd=tmp_path, env=env)
    payload = json.loads(proc.stdout)
    assert isinstance(payload, dict)
    return proc.returncode, payload


def test_turn_context_rejects_invalid_identifiers_and_pagination_bounds(tmp_path: Path) -> None:
    registry, _ = _write_registered_goal(tmp_path)
    cases = [
        (["--goal-id", "   ", "--agent-id", "a1"], "--goal-id"),
        (["--goal-id", "../escape", "--agent-id", "a1"], "--goal-id"),
        (["--goal-id", "bad/goal", "--agent-id", "a1"], "--goal-id"),
        (["--goal-id", "g\x1f1", "--agent-id", "a1"], "--goal-id"),
        (["--goal-id", "g1", "--agent-id", "   "], "--agent-id"),
        (["--goal-id", "g1", "--agent-id", "a\x1f1"], "--agent-id"),
        (["--goal-id", "g1", "--agent-id", "a1", "--todo-id", "   "], "--todo-id"),
        (["--goal-id", "g1", "--agent-id", "a1", "--todo-id", "t\x1f1"], "--todo-id"),
        (["--goal-id", "g1", "--agent-id", "a1", "--result-node", "   "], "--result-node"),
        (["--goal-id", "g1", "--agent-id", "a1", "--result-revision", "   "], "--result-revision"),
        (["--goal-id", "g1", "--agent-id", "a1", "--result-limit", "0"], "--result-limit"),
        (["--goal-id", "g1", "--agent-id", "a1", "--result-limit", "21"], "--result-limit"),
        (["--goal-id", "g1", "--agent-id", "a1", "--result-offset", "-1"], "--result-offset"),
    ]
    for args, expected_flag in cases:
        rc, payload = _run_turn_context_json(tmp_path, *args, registry=registry)
        assert rc == 1, args
        assert payload["ok"] is False
        assert expected_flag in str(payload.get("error") or "")
        assert str(tmp_path) not in str(payload.get("error") or "")


def test_turn_context_rejects_invalid_runtime_root_and_registry_paths(tmp_path: Path) -> None:
    registry, _ = _write_registered_goal(tmp_path)
    regular_file = tmp_path / "regular.txt"
    regular_file.write_text("hello", encoding="utf-8")
    broken_link = tmp_path / "broken-link"
    broken_link.symlink_to(tmp_path / "missing-target")

    runtime_cases = [
        ("", "--runtime-root"),
        ("   ", "--runtime-root"),
        ("bad\x1froot", "--runtime-root"),
        ("~loopx-missing-user-xyz/rt", "--runtime-root"),
        (str(regular_file), "--runtime-root"),
        (str(broken_link), "--runtime-root"),
        (str(regular_file / "child"), "--runtime-root"),
    ]
    for rt_arg, expected_flag in runtime_cases:
        rc, payload = _run_turn_context_json(
            tmp_path,
            "--goal-id",
            "g1",
            "--agent-id",
            "a1",
            registry=registry,
            runtime_root=rt_arg,
        )
        assert rc == 1, rt_arg
        assert payload["ok"] is False
        assert expected_flag in str(payload.get("error") or "")
        assert str(tmp_path) not in str(payload.get("error") or "")

    registry_cases = [
        tmp_path,
        tmp_path / "missing-registry.json",
        broken_link,
        regular_file / "registry.json",
    ]
    for bad_reg in registry_cases:
        rc, payload = _run_turn_context_json(
            tmp_path,
            "--goal-id",
            "g1",
            "--agent-id",
            "a1",
            registry=bad_reg,
        )
        assert rc == 1, bad_reg
        assert payload["ok"] is False
        assert "--registry" in str(payload.get("error") or "")
        assert str(tmp_path) not in str(payload.get("error") or "")


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="POSIX FIFO required")
def test_turn_context_rejects_fifo_registry_and_runtime_root_without_blocking(
    tmp_path: Path,
) -> None:
    registry, _ = _write_registered_goal(tmp_path)
    fifo = tmp_path / "pipe.fifo"
    os.mkfifo(fifo)

    rc_reg, payload_reg = _run_turn_context_json(
        tmp_path,
        "--goal-id",
        "g1",
        "--agent-id",
        "a1",
        registry=fifo,
    )
    assert rc_reg == 1
    assert payload_reg["ok"] is False
    assert "regular file" in str(payload_reg.get("error") or "")
    assert str(tmp_path) not in str(payload_reg.get("error") or "")

    rc_rt, payload_rt = _run_turn_context_json(
        tmp_path,
        "--goal-id",
        "g1",
        "--agent-id",
        "a1",
        registry=registry,
        runtime_root=str(fifo),
    )
    assert rc_rt == 1
    assert payload_rt["ok"] is False
    assert "directory" in str(payload_rt.get("error") or "")
    assert str(tmp_path) not in str(payload_rt.get("error") or "")


def test_turn_context_positive_with_isolated_home_symlink_and_trailing_space_dir(
    tmp_path: Path,
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    trailing_rt = fake_home / "runtime-space "
    trailing_rt.mkdir()
    registry, _ = _write_registered_goal(tmp_path, runtime_root=trailing_rt)
    reg_link = fake_home / "registry-link.json"
    reg_link.symlink_to(registry)
    env = {"HOME": str(fake_home), "USERPROFILE": str(fake_home)}

    rc, payload = _run_turn_context_json(
        tmp_path,
        "--goal-id",
        "g1",
        "--agent-id",
        "a1",
        "--result-limit",
        "5",
        "--result-offset",
        "0",
        registry=reg_link,
        runtime_root="~/runtime-space ",
        env=env,
    )
    assert rc == 0, payload
    assert payload["ok"] is True
    assert payload["goal_id"] == "g1"
    assert payload["agent_id"] == "a1"

    md_proc = _run_cli(
        "--registry",
        str(tmp_path),
        "--format",
        "markdown",
        "explore",
        "turn-context",
        "--goal-id",
        "g1",
        "--agent-id",
        "a1",
        cwd=tmp_path,
    )
    assert md_proc.returncode == 1
    assert "- ok: `False`" in md_proc.stdout
    assert "--registry" in md_proc.stdout
    assert str(tmp_path) not in md_proc.stdout


def test_handle_explore_turn_context_direct_guards_oversized_and_unknown_tilde_registry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry, _ = _write_registered_goal(tmp_path)
    captured: list[dict[str, object]] = []

    def capture(payload: dict[str, object], _fmt: str, _renderer: object) -> None:
        captured.append(payload)

    rc_tilde = mod.handle_explore_turn_context(
        argparse.Namespace(
            goal_id="g1",
            agent_id="a1",
            todo_id=None,
            result_limit=3,
            result_offset=0,
            result_node=None,
            result_revision=None,
            registry="~loopx-missing-user-xyz/registry.json",
        ),
        registry_path=Path("~loopx-missing-user-xyz/registry.json"),
        runtime_root_arg=None,
        print_payload=capture,
        output_format=lambda _args: "json",
    )
    assert rc_tilde == 1
    assert captured[-1]["ok"] is False
    assert "home directory" in str(captured[-1]["error"])

    monkeypatch.setattr(mod, "_MAX_REGISTRY_BYTES", 8)
    rc_big = mod.handle_explore_turn_context(
        argparse.Namespace(
            goal_id="g1",
            agent_id="a1",
            todo_id=None,
            result_limit=3,
            result_offset=0,
            result_node=None,
            result_revision=None,
        ),
        registry_path=registry,
        runtime_root_arg=None,
        print_payload=capture,
        output_format=lambda _args: "json",
    )
    assert rc_big == 1
    assert captured[-1]["ok"] is False
    assert "maximum size" in str(captured[-1]["error"])
