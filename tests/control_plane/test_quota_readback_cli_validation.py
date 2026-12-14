from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from typing import Any

import pytest

from loopx.cli_commands import quota_context_reader, quota_receipt


def _isolated_env(home: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env.pop("HOMEDRIVE", None)
    env.pop("HOMEPATH", None)
    env["LOOPX_USAGE_PING"] = "0"
    return env


def _write_registry(tmp_path: Path, *, goal_id: str = "goal-readback") -> Path:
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


@pytest.mark.parametrize(
    ("flag", "value"),
    [
        ("--goal-id", ""),
        ("--goal-id", "   "),
        ("--goal-id", " goal-readback "),
        ("--goal-id", "../escape"),
        ("--agent-id", ""),
        ("--agent-id", "   "),
        ("--agent-id", " agent-1 "),
        ("--agent-id", "agent-1\nnext"),
        ("--turn-instance-id", ""),
        ("--turn-instance-id", "   "),
        ("--turn-instance-id", " turn-1 "),
    ],
)
def test_quota_receipt_rejects_blank_and_malformed_identifiers(
    tmp_path: Path, flag: str, value: str
) -> None:
    registry = _write_registry(tmp_path)
    runtime_root = tmp_path / "rt"
    runtime_root.mkdir()
    base = {
        "--goal-id": "goal-readback",
        "--agent-id": "agent-1",
        "--turn-instance-id": "turn-1",
    }
    base[flag] = value
    argv = [
        "--registry",
        str(registry),
        "--runtime-root",
        str(runtime_root),
        "--format",
        "json",
        "quota",
        "receipt",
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


@pytest.mark.parametrize("blank_rt", ["", "   "])
@pytest.mark.parametrize("module", ["loopx.entrypoint", "loopx.cli"])
def test_quota_receipt_rejects_blank_runtime_root(
    tmp_path: Path, blank_rt: str, module: str
) -> None:
    registry = _write_registry(tmp_path)
    proc = _run_cli(
        "--registry",
        str(registry),
        "--runtime-root",
        blank_rt,
        "--format",
        "json",
        "quota",
        "receipt",
        "--goal-id",
        "goal-readback",
        "--agent-id",
        "agent-1",
        "--turn-instance-id",
        "turn-1",
        cwd=tmp_path,
        module=module,
    )
    assert proc.returncode == 1
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert "--runtime-root" in payload["error"]


def test_quota_receipt_rejects_file_fifo_broken_symlink_and_corrupt_registry(
    tmp_path: Path,
) -> None:
    registry = _write_registry(tmp_path)
    regular_file = tmp_path / "plain.txt"
    regular_file.write_text("x", encoding="utf-8")

    # Regular file as --runtime-root.
    proc = _run_cli(
        "--registry",
        str(registry),
        "--runtime-root",
        str(regular_file),
        "--format",
        "json",
        "quota",
        "receipt",
        "--goal-id",
        "goal-readback",
        "--agent-id",
        "agent-1",
        "--turn-instance-id",
        "turn-1",
        cwd=tmp_path,
    )
    assert proc.returncode == 1
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert "--runtime-root must be a directory" in payload["error"]
    assert str(tmp_path) not in payload["error"]

    # Non-UTF-8 corrupt registry.
    bad_reg = tmp_path / "bad.json"
    bad_reg.write_bytes(b"\xff\xfe{bad")
    res = quota_receipt.read_quota_receipt(
        argparse.Namespace(
            goal_id="goal-readback",
            agent_id="agent-1",
            turn_instance_id="turn-1",
            include_settlement=False,
        ),
        registry_path=bad_reg,
        runtime_root_arg=str(tmp_path / "rt"),
        goal_ref_resolver=lambda: None,
    )
    assert res["ok"] is False
    assert res["error"] == "registry must be readable JSON"
    assert str(tmp_path) not in str(res["error"])

    # Directory registry.
    reg_dir = tmp_path / "reg-dir"
    reg_dir.mkdir()
    res_dir = quota_receipt.read_quota_receipt(
        argparse.Namespace(
            goal_id="goal-readback",
            agent_id="agent-1",
            turn_instance_id="turn-1",
            include_settlement=False,
        ),
        registry_path=reg_dir,
        runtime_root_arg=str(tmp_path / "rt"),
        goal_ref_resolver=lambda: None,
    )
    assert res_dir["ok"] is False
    assert "--registry must be a regular file" in str(res_dir["error"])

    if os.name != "nt":
        broken_rt = tmp_path / "broken-rt"
        broken_rt.symlink_to(tmp_path / "missing-rt")
        res_broken = quota_receipt.read_quota_receipt(
            argparse.Namespace(
                goal_id="goal-readback",
                agent_id="agent-1",
                turn_instance_id="turn-1",
                include_settlement=False,
            ),
            registry_path=registry,
            runtime_root_arg=str(broken_rt),
            goal_ref_resolver=lambda: None,
        )
        assert res_broken["ok"] is False
        assert "broken symlink" in str(res_broken["error"])

        fifo = tmp_path / "reg.fifo"
        os.mkfifo(fifo)
        res_fifo = quota_receipt.read_quota_receipt(
            argparse.Namespace(
                goal_id="goal-readback",
                agent_id="agent-1",
                turn_instance_id="turn-1",
                include_settlement=False,
            ),
            registry_path=fifo,
            runtime_root_arg=str(tmp_path / "rt"),
            goal_ref_resolver=lambda: None,
        )
        assert res_fifo["ok"] is False
        assert "--registry must be a regular file" in str(res_fifo["error"])

        res_tilde = quota_receipt.read_quota_receipt(
            argparse.Namespace(
                goal_id="goal-readback",
                agent_id="agent-1",
                turn_instance_id="turn-1",
                include_settlement=False,
            ),
            registry_path=registry,
            runtime_root_arg="~loopx-missing-user-xyz/rt",
            goal_ref_resolver=lambda: None,
        )
        assert res_tilde["ok"] is False
        assert "home directory" in str(res_tilde["error"])
        assert "loopx-missing-user-xyz" not in str(res_tilde["error"])


def test_quota_receipt_positive_control_with_tilde_runtime_root(
    tmp_path: Path,
) -> None:
    registry = _write_registry(tmp_path)
    home = tmp_path / "isolated-home"
    home.mkdir()
    (home / "rt").mkdir()

    proc = _run_cli(
        "--registry",
        str(registry),
        "--runtime-root",
        "~/rt",
        "--format",
        "json",
        "quota",
        "receipt",
        "--goal-id",
        "goal-readback",
        "--agent-id",
        "agent-1",
        "--turn-instance-id",
        "turn-1",
        cwd=tmp_path,
        env=_isolated_env(home),
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    payload = json.loads(proc.stdout)
    assert payload["ok"] is True
    assert payload["agent_id"] == "agent-1"
    assert payload["heartbeat_receipt"] is None


@pytest.mark.parametrize(
    ("flag", "value", "expected_fragment"),
    [
        ("--reference-file", "", "--reference-file must be a non-empty path"),
        ("--reference-file", "   ", "--reference-file must be a non-empty path"),
        ("--capture-file", "", "--capture-file must be a non-empty path"),
        ("--capture-file", "   ", "--capture-file must be a non-empty path"),
        ("--codex-context-dir", "", "--codex-context-dir must be a non-empty path"),
        ("--codex-context-root", "   ", "--codex-context-root must be a non-empty path"),
        ("--capture-sha256", "", "--capture-sha256 must be non-empty"),
        ("--selection-sha256", "   ", "--selection-sha256 must be non-empty"),
    ],
)
def test_context_read_rejects_explicit_blank_flags_without_session_fallthrough(
    tmp_path: Path, flag: str, value: str, expected_fragment: str
) -> None:
    proc = _run_cli(
        "--format",
        "json",
        "quota",
        "context-read",
        flag,
        value,
        cwd=tmp_path,
    )
    assert proc.returncode == 1
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert expected_fragment in payload["reason"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX ~user expansion behavior")
@pytest.mark.parametrize(
    "flag",
    [
        "--reference-file",
        "--capture-file",
        "--codex-context-dir",
        "--codex-context-root",
    ],
)
def test_context_read_rejects_unknown_tilde_user_without_traceback(
    tmp_path: Path, flag: str
) -> None:
    proc = _run_cli(
        "--format",
        "json",
        "quota",
        "context-read",
        flag,
        "~loopx-missing-user-xyz/item",
        cwd=tmp_path,
    )
    assert proc.returncode == 1
    assert "Traceback" not in proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["ok"] is False
    assert f"{flag} home directory could not be resolved" in payload["reason"]
    assert "loopx-missing-user-xyz" not in payload["reason"]


@pytest.mark.skipif(os.name == "nt", reason="POSIX FIFO and symlink behavior")
def test_context_read_rejects_fifo_and_broken_symlink_without_blocking(
    tmp_path: Path,
) -> None:
    fifo = tmp_path / "capture.fifo"
    os.mkfifo(fifo)
    broken = tmp_path / "broken.reader.json"
    broken.symlink_to(tmp_path / "missing.reader.json")
    digest = hashlib.sha256(b"{}").hexdigest()

    for argv, expected in (
        (["--reference-file", str(fifo)], "--reference-file must be a regular file"),
        (["--reference-file", str(broken)], "--reference-file must not be a broken symlink"),
        (
            ["--capture-file", str(fifo), "--capture-sha256", digest],
            "--capture-file must be a regular file",
        ),
        (
            ["--capture-file", str(broken), "--capture-sha256", digest],
            "--capture-file must not be a broken symlink",
        ),
    ):
        proc = _run_cli(
            "--format",
            "json",
            "quota",
            "context-read",
            *argv,
            cwd=tmp_path,
        )
        assert proc.returncode == 1
        assert "Traceback" not in proc.stderr
        payload = json.loads(proc.stdout)
        assert payload["ok"] is False
        assert expected in payload["reason"]
        assert str(tmp_path) not in payload["reason"]


def test_context_read_positive_control_reads_capture_under_tilde_home(
    tmp_path: Path,
) -> None:
    home = tmp_path / "isolated-home"
    home.mkdir()
    capture_dir = home / "cap"
    capture_dir.mkdir(mode=0o700)
    capture_file = capture_dir / "decision.json"
    raw = json.dumps({"ok": True, "mode": "should-run"}).encode("utf-8")
    capture_file.write_bytes(raw)
    capture_file.chmod(0o600)
    digest = hashlib.sha256(raw).hexdigest()

    proc = _run_cli(
        "--format",
        "json",
        "quota",
        "context-read",
        "--capture-file",
        "~/cap/decision.json",
        "--capture-sha256",
        digest,
        cwd=tmp_path,
        env=_isolated_env(home),
    )
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    payload = json.loads(proc.stdout)
    assert payload["ok"] is True
    assert '"should-run"' in payload["content"]


def test_quota_receipt_redacts_oserror_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry = _write_registry(tmp_path)
    rt = tmp_path / "rt"
    rt.mkdir()

    def _boom(*_args: Any, **_kwargs: Any) -> Any:
        raise PermissionError(f"denied {tmp_path}/secret/rollout.jsonl")

    monkeypatch.setattr(quota_receipt, "find_heartbeat_receipt", _boom)
    res = quota_receipt.read_quota_receipt(
        argparse.Namespace(
            goal_id="goal-readback",
            agent_id="agent-1",
            turn_instance_id="turn-1",
            include_settlement=False,
        ),
        registry_path=registry,
        runtime_root_arg=str(rt),
        goal_ref_resolver=lambda: None,
    )
    assert res["ok"] is False
    assert res["error"] == "quota receipt filesystem operation failed"
    assert str(tmp_path) not in str(res["error"])

    # Sanity check direct Path argument support in read_context_capture.
    direct = quota_context_reader.read_context_capture(
        argparse.Namespace(
            format="json",
            offset=0,
            page_bytes=None,
            reference_file=tmp_path / "missing-ref.json",
            capture_file=None,
            capture_sha256=None,
            codex_context_dir=None,
            codex_context_root=None,
        )
    )
    assert direct["ok"] is False
