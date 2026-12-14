"""CLI and I/O validation regression tests for `resolve-agent-thread` and `resolve-peer-route`."""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from loopx.control_plane.collaboration.peer_host_route import resolve_peer_host_route
from loopx.thread_agent_binding import resolve_registry_thread_agent_binding

REPO_ROOT = Path(__file__).resolve().parents[2]
UNKNOWN_TILDE_USER = "~loopx-missing-user-xyz"


def _run_cli(
    *args: str,
    module: str = "loopx.entrypoint",
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> tuple[int, str, str]:
    run_env = os.environ.copy()
    if env:
        run_env.update(env)
    proc = subprocess.run(
        [sys.executable, "-m", module, *args],
        cwd=str(cwd or REPO_ROOT),
        env=run_env,
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr


def _run_json(
    *args: str,
    module: str = "loopx.entrypoint",
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
) -> tuple[int, dict[str, object]]:
    rc, stdout, stderr = _run_cli(*args, module=module, cwd=cwd, env=env)
    assert "Traceback" not in stdout
    assert "Traceback" not in stderr
    payload = json.loads(stdout)
    assert isinstance(payload, dict)
    return rc, payload


def _write_registry(path: Path) -> Path:
    path.write_text(
        json.dumps(
            {
                "goals": [
                    {
                        "id": "demo-goal",
                        "repo": str(path.parent),
                        "coordination": {
                            "registered_agents": ["reviewer"],
                            "thread_agent_bindings": [
                                {
                                    "agent_id": "reviewer",
                                    "host_surface": "agy",
                                    "thread_id": "conv-123",
                                }
                            ],
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    return path


@pytest.mark.parametrize("module", ["loopx.entrypoint", "loopx.cli"])
def test_subcommand_format_flag_supported_for_both_resolution_commands(
    tmp_path: Path,
    module: str,
) -> None:
    registry = _write_registry(tmp_path / "registry.json")
    rc, payload = _run_json(
        "--registry",
        str(registry),
        "resolve-agent-thread",
        "--format",
        "json",
        "--thread-id",
        "conv-123",
        "--host-surface",
        "agy",
        module=module,
        cwd=tmp_path,
    )
    assert rc == 0
    assert payload["ok"] is True
    assert payload["status"] == "bound"
    assert payload["goal_id"] == "demo-goal"
    assert payload["agent_id"] == "reviewer"

    rc, peer_payload = _run_json(
        "--registry",
        str(registry),
        "resolve-peer-route",
        "--format",
        "json",
        "--goal-id",
        "demo-goal",
        "--agent-id",
        "absent",
        module=module,
        cwd=tmp_path,
    )
    assert rc == 0
    assert peer_payload["ok"] is True
    assert peer_payload["status"] == "not_authorized"
    assert peer_payload["reason"] == "peer_not_registered"


@pytest.mark.parametrize(
    ("flag", "bad_value", "expected_fragment"),
    [
        ("--goal-id", "", "--goal-id must be non-empty"),
        ("--goal-id", "   ", "--goal-id must be non-empty"),
        ("--goal-id", " goal ", "--goal-id must not have leading or trailing whitespace"),
        ("--goal-id", "../escape", "goal id must be a single path segment"),
        ("--goal-id", "bad\nid", "--goal-id contains invalid control characters"),
        ("--agent-id", "", "--agent-id must be non-empty"),
        ("--agent-id", "   ", "--agent-id must be non-empty"),
        ("--agent-id", " agent ", "--agent-id must not have leading or trailing whitespace"),
        ("--agent-id", "a\x1fb", "--agent-id contains invalid control characters"),
        ("--host-surface", "", "--host-surface must be non-empty"),
        ("--host-surface", "   ", "--host-surface must be non-empty"),
        ("--host-surface", " agy ", "--host-surface must not have leading or trailing whitespace"),
        ("--thread-link", "", "--thread-link must be non-empty"),
        ("--thread-link", "   ", "--thread-link must be non-empty"),
        ("--thread-link", "codex://threads/a\nb", "--thread-link contains invalid control characters"),
    ],
)
def test_resolve_peer_route_rejects_invalid_identifier_and_filter_flags(
    tmp_path: Path,
    flag: str,
    bad_value: str,
    expected_fragment: str,
) -> None:
    registry = _write_registry(tmp_path / "registry.json")
    args = [
        "--registry",
        str(registry),
        "resolve-peer-route",
        "--format",
        "json",
        "--goal-id",
        "demo-goal",
        "--agent-id",
        "reviewer",
    ]
    if flag in args:
        args[args.index(flag) + 1] = bad_value
    else:
        args.extend([flag, bad_value])
    rc, payload = _run_json(*args, cwd=tmp_path)
    assert rc == 1
    assert payload["ok"] is False
    assert payload["status"] == "unavailable"
    assert payload["reason"] == "invalid_request"
    assert expected_fragment in str(payload["error"])


def test_resolve_peer_route_preserves_invalid_thread_link_contract(tmp_path: Path) -> None:
    registry = _write_registry(tmp_path / "registry.json")
    payload = resolve_peer_host_route(
        registry,
        goal_id="demo-goal",
        agent_id="reviewer",
        thread_link="codex://settings",
    )
    assert payload["status"] == "unavailable"
    assert payload["reason"] == "invalid_thread_link"


def test_resolve_peer_route_markdown_renders_ok_error_and_next_action(
    tmp_path: Path,
) -> None:
    registry = _write_registry(tmp_path / "registry.json")
    rc, stdout, stderr = _run_cli(
        "--registry",
        str(registry),
        "resolve-peer-route",
        "--format",
        "markdown",
        "--goal-id",
        "   ",
        "--agent-id",
        "reviewer",
        cwd=tmp_path,
    )
    assert rc == 1
    assert "Traceback" not in stderr
    assert "- ok: `False`" in stdout
    assert "- reason: `invalid_request`" in stdout
    assert "--goal-id must be non-empty" in stdout

    reg_dir = tmp_path / "reg-dir"
    reg_dir.mkdir()
    rc, stdout, stderr = _run_cli(
        "--registry",
        str(reg_dir),
        "resolve-peer-route",
        "--format",
        "markdown",
        "--goal-id",
        "demo-goal",
        "--agent-id",
        "reviewer",
        cwd=tmp_path,
    )
    assert rc == 1
    assert "Traceback" not in stderr
    assert "- ok: `False`" in stdout
    assert "- next_action:" in stdout
    assert str(tmp_path) not in stdout


def test_registry_directory_broken_symlink_fifo_corrupt_and_tilde_fail_closed(
    tmp_path: Path,
) -> None:
    reg_dir = tmp_path / "secret-dir"
    reg_dir.mkdir()
    broken_link = tmp_path / "secret-broken.json"
    broken_link.symlink_to(tmp_path / "missing-target.json")
    corrupt = tmp_path / "secret-corrupt.json"
    corrupt.write_text("{not-json", encoding="utf-8")
    non_utf8 = tmp_path / "secret-nonutf8.json"
    non_utf8.write_bytes(b"\xff\xfe\xfd")
    list_json = tmp_path / "secret-list.json"
    list_json.write_text("[]", encoding="utf-8")
    bad_paths: list[Path] = [reg_dir, broken_link, corrupt, non_utf8, list_json]
    if hasattr(os, "mkfifo"):
        fifo = tmp_path / "secret-reg.fifo"
        os.mkfifo(fifo)
        bad_paths.append(fifo)

    for bad_path in bad_paths:
        rc, peer = _run_json(
            "--registry",
            str(bad_path),
            "resolve-peer-route",
            "--format",
            "json",
            "--goal-id",
            "demo-goal",
            "--agent-id",
            "reviewer",
            cwd=tmp_path,
        )
        assert rc == 1
        assert peer["ok"] is False
        assert peer["reason"] == "agent_inventory_unavailable"
        assert str(tmp_path) not in json.dumps(peer)

        rc, thread = _run_json(
            "--registry",
            str(bad_path),
            "resolve-agent-thread",
            "--format",
            "json",
            "--thread-id",
            "conv-123",
            "--host-surface",
            "agy",
            cwd=tmp_path,
        )
        assert rc == 1
        assert thread["ok"] is False
        assert thread["error_kind"] == "thread_agent_binding_resolution_failed"
        assert str(tmp_path) not in json.dumps(thread)

    if os.name != "nt":
        peer_tilde = resolve_peer_host_route(
            Path(f"{UNKNOWN_TILDE_USER}/registry.json"),
            goal_id="demo-goal",
            agent_id="reviewer",
        )
        assert peer_tilde["ok"] is False
        assert peer_tilde["reason"] == "agent_inventory_unavailable"

        with pytest.raises(OSError):
            resolve_registry_thread_agent_binding(
                registry_path=Path(f"{UNKNOWN_TILDE_USER}/registry.json"),
                host_surface="agy",
                thread_id="conv-123",
            )


def test_resolve_agent_thread_rejects_control_char_host_surface_and_allows_valid_symlink(
    tmp_path: Path,
) -> None:
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    real_registry = _write_registry(fake_home / "registry.json")
    symlink_registry = fake_home / "registry-link.json"
    symlink_registry.symlink_to(real_registry)

    rc, bad = _run_json(
        "--registry",
        str(real_registry),
        "resolve-agent-thread",
        "--format",
        "json",
        "--thread-id",
        "conv-123",
        "--host-surface",
        "agy\x1f",
        cwd=tmp_path,
    )
    assert rc == 1
    assert bad["ok"] is False
    assert bad["error_kind"] == "thread_agent_binding_invalid_request"

    env = {"HOME": str(fake_home), "USERPROFILE": str(fake_home)}
    rc, good = _run_json(
        "--registry",
        "~/registry-link.json",
        "resolve-agent-thread",
        "--format",
        "json",
        "--thread-id",
        "conv-123",
        "--host-surface",
        "agy",
        cwd=tmp_path,
        env=env,
    )
    assert rc == 0
    assert good["ok"] is True
    assert good["status"] == "bound"
    assert good["goal_id"] == "demo-goal"
