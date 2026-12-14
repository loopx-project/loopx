from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from loopx.cli import main as cli_main
from loopx.file_lock import LOCK_ACQUIRE_TIMEOUT_ERROR_CODE, LockAcquireTimeoutError


def _make_registered_fixture(tmp_path: Path) -> tuple[Path, Path]:
    registry = tmp_path / "registry.json"
    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    project = tmp_path / "project"
    state_file = project / ".loopx" / "goals" / "goal-1" / "ACTIVE_GOAL_STATE.md"
    state_file.parent.mkdir(parents=True)
    state_file.write_text("# Active Goal State\n", encoding="utf-8")
    registry.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "goals": [
                    {
                        "id": "goal-1",
                        "goal_instance_id": "goal-instance-1",
                        "project_path": str(project),
                        "state_file": str(state_file),
                        "status": "active",
                        "registered_agents": [
                            {
                                "agent_id": "agent-a",
                                "role": "worker",
                                "scope": "scope-a",
                                "status": "active",
                            },
                            {
                                "agent_id": "agent-b",
                                "role": "reviewer",
                                "scope": "scope-b",
                                "status": "active",
                            },
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return registry, runtime_root


def _run_cli(
    capsys: pytest.CaptureFixture[str],
    registry: Path,
    runtime_root: Path,
    *args: str,
) -> tuple[int, dict[str, Any]]:
    code = cli_main(
        [
            "--format",
            "json",
            "--registry",
            str(registry),
            "--runtime-root",
            str(runtime_root),
            "manager-inbox",
            *args,
        ]
    )
    captured = capsys.readouterr()
    return code, json.loads(captured.out)


def _valid_brief_payload() -> dict[str, Any]:
    return {
        "schema_version": "collaboration_brief_v0",
        "purpose": "Independent verification of the fixture output.",
        "context": "Verify the sample output without altering repository state.",
        "constraints": ["Read-only verification only."],
        "inputs": [],
        "acceptance": ["Return a concise pass/fail verdict."],
        "return_requirement": "Return the pass/fail verdict and any concrete gap.",
    }


@pytest.mark.parametrize(
    ("action", "extra_args", "expected_fragment"),
    [
        ("read", ["--decision", "adopt"], "--decision is not supported"),
        ("read", ["--reason", "note"], "--reason is not supported"),
        ("read", ["--peer-agent-id", "agent-b"], "--peer-agent-id is not supported"),
        ("read", ["--reply-text", "hello"], "--reply-text is not supported"),
        ("read", ["--phase", "decision"], "--phase is not supported"),
        ("read", ["--brief-file", "brief.json"], "--brief-file is not supported"),
        ("read", ["--parent-request-id", "req-1"], "--parent-request-id is not supported"),
        ("read", ["--require-host-route"], "--require-host-route is not supported"),
        ("read", ["--peer-thread-link", "https://example.invalid/t/1"], "--peer-thread-link is not supported"),
        ("read", ["--peer-host-surface", "codex"], "--peer-host-surface is not supported"),
        ("read", ["--operation-id", "op-1"], "--operation-id is not supported"),
        ("read", ["--related-todo-id", "todo-1"], "--related-todo-id is not supported"),
        ("read", ["--evidence-id", "ev-1"], "--evidence-id is not supported"),
        ("read", ["--channel-id", "chan-1"], "--channel-id is not supported"),
        ("read", ["--ssh-host", "host-a"], "--ssh-host is not supported"),
        ("read", ["--read-goal-id", "goal-1"], "--read-goal-id is not supported"),
        ("read", ["--offset", "0"], "--offset is not supported"),
        ("read", ["--limit", "5"], "--limit is not supported"),
        ("read", ["--execute"], "--execute is not supported"),
        ("status", ["--execute"], "--execute is not supported"),
        ("status", ["--decision", "adopt"], "--decision is not supported"),
        ("reconciliation", ["--execute"], "--execute is not supported"),
        ("request", ["--request-id", "req-1"], "--request-id is not supported"),
        ("request", ["--offset", "1"], "--offset is not supported"),
        ("request", ["--limit", "1"], "--limit is not supported"),
        ("acknowledge", ["--reply-text", "hi"], "--reply-text is not supported"),
    ],
)
def test_cross_action_flags_fail_closed(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    action: str,
    extra_args: list[str],
    expected_fragment: str,
) -> None:
    registry, runtime_root = _make_registered_fixture(tmp_path)
    code, payload = _run_cli(
        capsys,
        registry,
        runtime_root,
        action,
        "--goal-id",
        "goal-1",
        "--agent-id",
        "agent-a",
        *extra_args,
    )
    assert code == 1
    assert payload["ok"] is False
    assert expected_fragment in payload["error"]


@pytest.mark.parametrize(
    ("action", "extra_args", "expected_fragment"),
    [
        ("read", ["--goal-id", "   ", "--agent-id", "agent-a"], "--goal-id"),
        ("read", ["--goal-id", "goal-1", "--agent-id", "   "], "--agent-id"),
        ("read", ["--goal-id", "goal-1", "--agent-id", "agent-a", "--turn-instance-id", "   "], "--turn-instance-id"),
        ("read", ["--goal-id", "goal-1", "--agent-id", "agent-a", "--cursor", ""], "--cursor"),
        ("read", ["--goal-id", "goal-1", "--agent-id", "agent-a", "--operation-cursor", "  "], "--operation-cursor"),
        ("read", ["--goal-id", "goal-1", "--agent-id", "agent-a", "--request-id", "bad\x1fid"], "--request-id"),
        ("acknowledge", ["--goal-id", "goal-1", "--agent-id", "agent-a", "--request-revision", "0"], "--request-revision"),
        ("acknowledge", ["--goal-id", "goal-1", "--agent-id", "agent-a", "--request-revision", "-2"], "--request-revision"),
        ("report", ["--goal-id", "goal-1", "--agent-id", "agent-a", "--update-id", "   "], "--update-id"),
        ("report", ["--goal-id", "goal-1", "--agent-id", "agent-a", "--attachment-ref", ""], "--attachment-ref"),
        ("link", ["--goal-id", "goal-1", "--agent-id", "agent-a", "--related-todo-id", "   "], "--related-todo-id"),
        ("link", ["--goal-id", "goal-1", "--agent-id", "agent-a", "--evidence-id", "bad\x00id"], "--evidence-id"),
        ("acknowledge-return", ["--goal-id", "goal-1", "--agent-id", "agent-a", "--result-key", ""], "--result-key"),
        ("acknowledge-return", ["--goal-id", "goal-1", "--agent-id", "agent-a", "--read-token", "   "], "--read-token"),
        (
            "original-conversation",
            [
                "--goal-id",
                "goal-1",
                "--agent-id",
                "agent-a",
                "--conversation-operation",
                "discover",
                "--conversation-file",
                "placeholder.json",
                "--chat-url",
                "   ",
            ],
            "--chat-url",
        ),
        (
            "control",
            [
                "--goal-id",
                "goal-1",
                "--goal-instance-id",
                "goal-instance-1",
                "--request-id",
                "req-1",
                "--control-operation",
                "inspect",
                "--peer-agent-id",
                "agent-b",
                "--control-file",
                "",
            ],
            "--control-file",
        ),
        (
            "request",
            [
                "--goal-id",
                "goal-1",
                "--agent-id",
                "agent-a",
                "--peer-agent-id",
                "agent-b",
                "--brief-file",
                "   ",
            ],
            "--brief-file",
        ),
        (
            "request",
            [
                "--goal-id",
                "goal-1",
                "--agent-id",
                "agent-a",
                "--peer-agent-id",
                "agent-b",
                "--brief-file",
                "placeholder.json",
                "--peer-thread-link",
                "",
            ],
            "--peer-thread-link",
        ),
    ],
)
def test_blank_control_char_and_numeric_bounds_fail_closed(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    action: str,
    extra_args: list[str],
    expected_fragment: str,
) -> None:
    registry, runtime_root = _make_registered_fixture(tmp_path)
    code, payload = _run_cli(capsys, registry, runtime_root, action, *extra_args)
    assert code == 1
    assert payload["ok"] is False
    assert expected_fragment in payload["error"]


@pytest.mark.parametrize("flag", ["--codex-context-dir", "--codex-context-root"])
def test_context_directory_options_validate_paths_fail_closed(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    flag: str,
) -> None:
    registry, runtime_root = _make_registered_fixture(tmp_path)
    monkeypatch.delenv("CODEX_THREAD_ID", raising=False)

    # Blank path
    code, payload = _run_cli(
        capsys, registry, runtime_root, "read", "--goal-id", "goal-1", "--agent-id", "agent-a", flag, ""
    )
    assert code == 1 and payload["ok"] is False and flag in payload["error"]

    # Regular file instead of directory
    reg_file = tmp_path / "not-a-dir.txt"
    reg_file.write_text("data", encoding="utf-8")
    code, payload = _run_cli(
        capsys, registry, runtime_root, "read", "--goal-id", "goal-1", "--agent-id", "agent-a", flag, str(reg_file)
    )
    assert code == 1 and payload["ok"] is False and "must be a directory" in payload["error"]
    assert str(tmp_path) not in payload["error"]

    # Non-directory parent ancestor
    code, payload = _run_cli(
        capsys,
        registry,
        runtime_root,
        "read",
        "--goal-id",
        "goal-1",
        "--agent-id",
        "agent-a",
        flag,
        str(reg_file / "child"),
    )
    assert code == 1 and payload["ok"] is False and "parent path must be a directory" in payload["error"]
    assert str(tmp_path) not in payload["error"]

    # Broken symlink
    broken = tmp_path / f"broken-{flag.lstrip('-')}"
    broken.symlink_to(tmp_path / "missing-target")
    code, payload = _run_cli(
        capsys, registry, runtime_root, "read", "--goal-id", "goal-1", "--agent-id", "agent-a", flag, str(broken)
    )
    assert code == 1 and payload["ok"] is False and "broken symlink" in payload["error"]

    # Valid isolated-HOME tilde directory succeeds
    home_dir = tmp_path / "isolated-home"
    ctx_dir = home_dir / "ctx space "
    ctx_dir.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home_dir))
    monkeypatch.setenv("USERPROFILE", str(home_dir))
    code, payload = _run_cli(
        capsys,
        registry,
        runtime_root,
        "read",
        "--goal-id",
        "goal-1",
        "--agent-id",
        "agent-a",
        flag,
        "~/ctx space ",
    )
    assert code == 0 and payload["ok"] is True

    if os.name == "posix":
        code, payload = _run_cli(
            capsys,
            registry,
            runtime_root,
            "read",
            "--goal-id",
            "goal-1",
            "--agent-id",
            "agent-a",
            flag,
            "~loopx-nonexistent-user-xyz/ctx",
        )
        assert code == 1 and payload["ok"] is False
        assert "unexpandable home directory" in payload["error"]


@pytest.mark.parametrize(
    ("action", "file_flag", "base_args"),
    [
        (
            "original-conversation",
            "--conversation-file",
            ["--goal-id", "goal-1", "--agent-id", "agent-a", "--conversation-operation", "discover"],
        ),
        (
            "control",
            "--control-file",
            [
                "--goal-id",
                "goal-1",
                "--goal-instance-id",
                "goal-instance-1",
                "--request-id",
                "req-1",
                "--control-operation",
                "inspect",
                "--peer-agent-id",
                "agent-b",
            ],
        ),
        (
            "request",
            "--brief-file",
            [
                "--goal-id",
                "goal-1",
                "--agent-id",
                "agent-a",
                "--peer-agent-id",
                "agent-b",
                "--operation-id",
                "op-json-check",
            ],
        ),
    ],
)
def test_json_file_flags_reject_invalid_targets_without_path_leaks(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    action: str,
    file_flag: str,
    base_args: list[str],
) -> None:
    registry, runtime_root = _make_registered_fixture(tmp_path)

    # 1. Missing file: no local path leak
    missing = tmp_path / "secret-missing.json"
    code, payload = _run_cli(capsys, registry, runtime_root, action, *base_args, file_flag, str(missing))
    assert code == 1 and payload["ok"] is False
    assert "does not exist" in payload["error"]
    assert str(tmp_path) not in payload["error"]
    assert "secret-missing.json" not in payload["error"]

    # 2. Directory target
    dir_target = tmp_path / f"dir-{action}"
    dir_target.mkdir()
    code, payload = _run_cli(capsys, registry, runtime_root, action, *base_args, file_flag, str(dir_target))
    assert code == 1 and payload["ok"] is False
    assert "must be a regular file" in payload["error"]
    assert str(tmp_path) not in payload["error"]

    # 3. Broken symlink
    broken = tmp_path / f"broken-{action}.json"
    broken.symlink_to(tmp_path / "absent.json")
    code, payload = _run_cli(capsys, registry, runtime_root, action, *base_args, file_flag, str(broken))
    assert code == 1 and payload["ok"] is False
    assert "broken symlink" in payload["error"]

    # 4. Non-directory parent
    blocker = tmp_path / f"blocker-{action}.txt"
    blocker.write_text("x", encoding="utf-8")
    code, payload = _run_cli(
        capsys, registry, runtime_root, action, *base_args, file_flag, str(blocker / "payload.json")
    )
    assert code == 1 and payload["ok"] is False
    assert "parent path must be a directory" in payload["error"]

    # 5. Oversize (> 128_000 bytes)
    big = tmp_path / f"big-{action}.json"
    big.write_bytes(b"{" + b" " * 128_001 + b"}")
    code, payload = _run_cli(capsys, registry, runtime_root, action, *base_args, file_flag, str(big))
    assert code == 1 and payload["ok"] is False
    assert "too large" in payload["error"]

    # 6. Invalid UTF-8 bytes
    bad_utf8 = tmp_path / f"bad-utf8-{action}.json"
    bad_utf8.write_bytes(b"\xff\xfe\xfd")
    code, payload = _run_cli(capsys, registry, runtime_root, action, *base_args, file_flag, str(bad_utf8))
    assert code == 1 and payload["ok"] is False
    assert "valid UTF-8 JSON" in payload["error"]

    # 7. Non-object JSON
    arr_json = tmp_path / f"arr-{action}.json"
    arr_json.write_text("[1, 2, 3]", encoding="utf-8")
    code, payload = _run_cli(capsys, registry, runtime_root, action, *base_args, file_flag, str(arr_json))
    assert code == 1 and payload["ok"] is False

    # 8. POSIX unknown ~user and non-blocking FIFO
    if os.name == "posix":
        code, payload = _run_cli(
            capsys, registry, runtime_root, action, *base_args, file_flag, "~loopx-nonexistent-user-xyz/req.json"
        )
        assert code == 1 and payload["ok"] is False
        assert "unexpandable home directory" in payload["error"]

        fifo = tmp_path / f"pipe-{action}.fifo"
        os.mkfifo(fifo)
        proc = subprocess.run(
            [
                sys.executable,
                "-m",
                "loopx.entrypoint",
                "--format",
                "json",
                "--registry",
                str(registry),
                "--runtime-root",
                str(runtime_root),
                "manager-inbox",
                action,
                *base_args,
                file_flag,
                str(fifo),
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        assert proc.returncode == 1
        assert proc.stderr == ""
        fifo_payload = json.loads(proc.stdout)
        assert fifo_payload["ok"] is False
        assert "must be a regular file" in fifo_payload["error"]
        assert str(tmp_path) not in fifo_payload["error"]


def test_brief_file_tilde_path_with_trailing_space_succeeds(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry, runtime_root = _make_registered_fixture(tmp_path)
    home_dir = tmp_path / "home"
    brief_dir = home_dir / "briefs"
    brief_dir.mkdir(parents=True)
    brief_file = brief_dir / "packet.json "
    brief_file.write_text(json.dumps(_valid_brief_payload()), encoding="utf-8")
    monkeypatch.setenv("HOME", str(home_dir))
    monkeypatch.setenv("USERPROFILE", str(home_dir))

    code, payload = _run_cli(
        capsys,
        registry,
        runtime_root,
        "request",
        "--goal-id",
        "goal-1",
        "--agent-id",
        "agent-a",
        "--peer-agent-id",
        "agent-b",
        "--operation-id",
        "op-tilde-space",
        "--brief-file",
        "~/briefs/packet.json ",
    )
    assert code == 0, payload
    assert payload["ok"] is True
    assert payload["request_id"]


def test_os_error_sanitizes_local_path_while_preserving_lock_timeout(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry, runtime_root = _make_registered_fixture(tmp_path)

    def _boom(*_args: Any, **_kwargs: Any) -> Any:
        raise PermissionError(13, "Permission denied", "/private/secret/local/path/inbox.json")

    monkeypatch.setattr("loopx.control_plane.collaboration.peers.read_inbox", _boom)
    code, payload = _run_cli(
        capsys, registry, runtime_root, "read", "--goal-id", "goal-1", "--agent-id", "agent-a"
    )
    assert code == 1
    assert payload["ok"] is False
    assert payload["error"] == "Permission denied"
    assert "/private/secret/local/path" not in payload["error"]

    def _lock_timeout(*_args: Any, **_kwargs: Any) -> Any:
        raise LockAcquireTimeoutError(
            incident={
                "lock_name": "inbox.lock",
                "holder": {},
                "operator_action": "retry after the current holder finishes",
            },
            incident_recorded=False,
            incident_channel="test",
        )

    monkeypatch.setattr("loopx.control_plane.collaboration.peers.read_inbox", _lock_timeout)
    code, payload = _run_cli(
        capsys, registry, runtime_root, "read", "--goal-id", "goal-1", "--agent-id", "agent-a"
    )
    assert code == 1
    assert payload["ok"] is False
    assert payload.get("error_code") == LOCK_ACQUIRE_TIMEOUT_ERROR_CODE
