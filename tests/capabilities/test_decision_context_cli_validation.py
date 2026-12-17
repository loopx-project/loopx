from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from loopx.capabilities.decision_context import private_state, profile as dc_profile

REPO_ROOT = Path(__file__).resolve().parents[2]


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
    timeout: float = 15.0,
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


def _write_registry(
    tmp_path: Path,
    *,
    goal_repo: str | None = None,
) -> tuple[Path, Path, Path]:
    project = tmp_path / "project"
    project.mkdir(parents=True, exist_ok=True)
    (project / "ACTIVE_GOAL_STATE.md").write_text("# Active Goal State\n", encoding="utf-8")
    runtime = tmp_path / "runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps(
            {
                "schema_version": "loopx_registry_v0",
                "common_runtime_root": str(runtime),
                "goals": [
                    {
                        "id": "goal-dc-1",
                        "repo": str(project) if goal_repo is None else goal_repo,
                        "state_file": "ACTIVE_GOAL_STATE.md",
                        "coordination": {"registered_agents": ["agent-dc-1"]},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    return project, runtime, registry


def _write_disabled_profile(path: Path) -> Path:
    path.write_text(
        json.dumps(
            {
                "schema_version": dc_profile.DECISION_CONTEXT_PROFILE_SCHEMA_VERSION,
                "goal_id": "goal-dc-1",
                "enabled": False,
                "enabled_agents": ["agent-dc-1"],
                "source_provider_bindings": [],
                "sources": [],
                "automation": {
                    "automatic_capture": False,
                    "fail_open": True,
                },
            }
        ),
        encoding="utf-8",
    )
    return path


@pytest.mark.parametrize("module", ["loopx.cli", "loopx.entrypoint"])
def test_decision_context_cli_returns_structured_errors_without_tracebacks(
    tmp_path: Path, module: str
) -> None:
    _, runtime, registry = _write_registry(tmp_path)
    disabled = _write_disabled_profile(tmp_path / "disabled.json")
    base = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json", "decision-context"]

    cases = [
        (["inspect-profile", "--goal-id", "goal-dc-1", "--agent-id", "agent-dc-1", "--profile", ""], "--profile must be a non-empty path"),
        (["inspect-profile", "--goal-id", "   ", "--agent-id", "agent-dc-1"], "--goal-id must be a non-empty string"),
        (["source-manifest", "--goal-id", "goal-dc-1", "--agent-id", "agent-dc-1"], "--profile is required"),
        (["source-manifest", "--goal-id", "goal-dc-1", "--agent-id", "agent-dc-1", "--profile", str(disabled), "--observed-at", "   "], "--observed-at must be a non-empty string"),
        (["capture-status", "--goal-id", "goal-dc-1", "--agent-id", "agent-dc-1"], "--profile is required"),
        (["capture-status", "--goal-id", "goal-dc-1", "--agent-id", "agent-dc-1", "--profile", str(disabled), "--spool", ""], "--spool must be a non-empty path"),
        (["prepare-evidence", "--goal-id", "goal-dc-1", "--agent-id", "agent-dc-1", "--profile", str(disabled), "--decision-id", "d1", "--timeout-seconds", "0"], "--timeout-seconds must be a positive finite number"),
        (["prepare-evidence", "--goal-id", "goal-dc-1", "--agent-id", "agent-dc-1", "--profile", str(disabled), "--decision-id", "d1", "--timeout-seconds", "nan"], "--timeout-seconds must be a positive finite number"),
        (["prepare-evidence", "--goal-id", "goal-dc-1", "--agent-id", "agent-dc-1", "--profile", str(disabled), "--decision-id", "d1", "--source-id", "   "], "--source-id must be a non-empty string"),
        (["recall-context", "--goal-id", "goal-dc-1", "--agent-id", "agent-dc-1", "--profile", str(disabled), "--context-scope-ref", "s1", "--query", "q", "--query-summary", "qs", "--max-results", "0"], "--max-results must be a positive integer"),
        (["prepare-captured", "--goal-id", "goal-dc-1", "--agent-id", "agent-dc-1", "--profile", str(disabled), "--spool", str(tmp_path / "spool.db"), "--batch-id", "0", "--decision-id", "d1", "--rebase-json", str(disabled), "--pending-settlement", str(tmp_path / "pending.json")], "--batch-id must be a positive integer"),
        (["settle-review", "--goal-id", "goal-dc-1", "--agent-id", "agent-dc-1", "--profile", str(disabled), "--cursor-state", str(tmp_path / "cursor.json"), "--pending-settlement", str(tmp_path / "pending.json"), "--event-log", str(tmp_path / "events.jsonl"), "--actor-ref", "owner", "--reason-code", "ok", "--summary", "s", "--proposal-json", ""], "proposal JSON must be a non-empty path"),
    ]
    for extra, expected in cases:
        completed = _run_module(module, [*base, *extra], cwd=tmp_path)
        assert completed.returncode == 2, f"{extra} -> {completed.stderr or completed.stdout}"
        assert "Traceback" not in completed.stderr
        payload = json.loads(completed.stdout)
        assert payload["ok"] is False
        assert payload["status"] == "invalid_request"
        assert expected in payload["error"]

    # Markdown error rendering surfaces the error line cleanly.
    md = _run_module(
        module,
        ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "markdown", "decision-context", "source-manifest", "--goal-id", "goal-dc-1", "--agent-id", "agent-dc-1"],
        cwd=tmp_path,
    )
    assert md.returncode == 2
    assert "- error:" in md.stdout


def test_profile_and_private_state_bom_spaces_and_size_bounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spaced = tmp_path / "profile dir "
    spaced.mkdir()
    profile_file = _write_disabled_profile(spaced / "hook .json")
    status, loaded = dc_profile.resolve_decision_context_activation(
        goal_id="goal-dc-1", agent_id="agent-dc-1", profile_path=profile_file
    )
    assert status["status"] == "disabled" and loaded is not None

    bom_file = tmp_path / "bom.json"
    bom_file.write_bytes(b"\xef\xbb\xbf" + profile_file.read_bytes())
    bom_status, bom_loaded = dc_profile.resolve_decision_context_activation(
        goal_id="goal-dc-1", agent_id="agent-dc-1", profile_path=bom_file
    )
    assert bom_status["status"] == "disabled" and bom_loaded is not None

    monkeypatch.setattr(dc_profile, "MAX_DECISION_CONTEXT_FILE_BYTES", 16)
    with pytest.raises(ValueError, match="exceeds maximum size"):
        dc_profile.read_bounded_json_object(profile_file, label="decision-context profile")


@pytest.mark.skipif(os.name == "nt", reason="POSIX FIFO and symlink checks")
def test_fifo_and_dangling_symlink_fail_closed_without_hanging(tmp_path: Path) -> None:
    _, runtime, registry = _write_registry(tmp_path)
    profile_file = _write_disabled_profile(tmp_path / "disabled.json")
    loaded_profile = dc_profile.load_decision_context_profile(profile_file)
    fifo = tmp_path / "input.fifo"
    os.mkfifo(fifo)
    dangling = tmp_path / "dangling.json"
    dangling.symlink_to(tmp_path / "missing.json")

    # inspect-profile on FIFO returns profile_invalid promptly without hanging.
    fifo_res = _run_module(
        "loopx.cli",
        [
            "--registry", str(registry), "--runtime-root", str(runtime),
            "--format", "json", "decision-context", "inspect-profile",
            "--goal-id", "goal-dc-1", "--agent-id", "agent-dc-1",
            "--profile", str(fifo),
        ],
        cwd=tmp_path,
        timeout=5.0,
    )
    assert fifo_res.returncode == 0, fifo_res.stderr or fifo_res.stdout
    assert json.loads(fifo_res.stdout)["status"] == "profile_invalid"

    # Dangling symlink and FIFO cursor state must NOT silently collapse to {}.
    with pytest.raises(ValueError, match="unavailable"):
        private_state.load_private_decision_cursors(dangling, profile=loaded_profile)
    with pytest.raises(ValueError, match="regular file"):
        private_state.load_private_decision_cursors(fifo, profile=loaded_profile)
    with pytest.raises(ValueError, match="regular file"):
        private_state.load_private_pending_decision_settlement(fifo)


def test_tilde_home_expansion_uses_isolated_home(tmp_path: Path) -> None:
    home = tmp_path / "isolated-home"
    home.mkdir()
    _write_disabled_profile(home / "profile.json")
    _, runtime, registry = _write_registry(tmp_path / "ws")

    completed = _run_module(
        "loopx.cli",
        [
            "--registry", str(registry), "--runtime-root", str(runtime),
            "--format", "json", "decision-context", "inspect-profile",
            "--goal-id", "goal-dc-1", "--agent-id", "agent-dc-1",
            "--profile", "~/profile.json",
        ],
        cwd=tmp_path,
        env=_isolated_env(home),
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout
    payload = json.loads(completed.stdout)
    assert payload["ok"] is True and payload["status"] == "disabled"


@pytest.mark.skipif(os.name == "nt", reason="POSIX ~user expansion")
def test_unresolvable_tilde_user_fails_closed_without_traceback(tmp_path: Path) -> None:
    _, runtime, registry = _write_registry(tmp_path / "ok-ws")
    _, bad_rt, bad_reg = _write_registry(
        tmp_path / "bad-repo-ws", goal_repo="~unknown_loopx_user_xyz/repo"
    )
    cases = [
        ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json", "decision-context", "inspect-profile", "--goal-id", "goal-dc-1", "--agent-id", "agent-dc-1", "--profile", "~unknown_loopx_user_xyz/p.json"],
        ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json", "decision-context", "hook", "bind", "--goal-id", "goal-dc-1", "--agent-id", "agent-dc-1", "--expected-revision", "none", "--operation-id", "op1", "--profile", "~unknown_loopx_user_xyz/p.json"],
        ["--registry", str(bad_reg), "--runtime-root", str(bad_rt), "--format", "json", "decision-context", "hook", "read", "--goal-id", "goal-dc-1", "--agent-id", "agent-dc-1"],
    ]
    for argv in cases:
        completed = _run_module("loopx.entrypoint", argv, cwd=tmp_path)
        assert completed.returncode == 2, f"{argv} -> {completed.stderr or completed.stdout}"
        assert "Traceback" not in completed.stderr
        payload = json.loads(completed.stdout)
        assert payload["ok"] is False
        assert "home directory could not be expanded" in payload["error"]


def test_hook_cli_rejects_mismatched_flags_and_blank_options(tmp_path: Path) -> None:
    _, runtime, registry = _write_registry(tmp_path)
    disabled = _write_disabled_profile(tmp_path / "disabled.json")
    base = ["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json", "decision-context", "hook"]

    cases = [
        (["read", "--goal-id", "goal-dc-1", "--agent-id", "agent-dc-1", "--execute"], "--execute is not valid for hook read"),
        (["read", "--goal-id", "goal-dc-1", "--agent-id", "agent-dc-1", "--profile", str(disabled)], "--profile is not valid for hook read"),
        (["history", "--goal-id", "goal-dc-1", "--agent-id", "agent-dc-1", "--execute"], "--execute is not valid for hook history"),
        (["history", "--goal-id", "goal-dc-1", "--agent-id", "agent-dc-1", "--after-cursor", "   "], "--after-cursor must be a non-empty string"),
        (["turn-context", "--goal-id", "goal-dc-1", "--agent-id", "agent-dc-1", "--execute"], "--execute is not valid for hook turn-context"),
        (["turn-context", "--goal-id", "goal-dc-1", "--agent-id", "agent-dc-1", "--observed-at", "   "], "--observed-at must be a non-empty string"),
        (["unbind", "--goal-id", "goal-dc-1", "--agent-id", "agent-dc-1", "--expected-revision", "none", "--operation-id", "op1", "--profile", str(disabled)], "--profile is not valid for hook unbind"),
        (["bind", "--goal-id", "goal-dc-1", "--agent-id", "agent-dc-1", "--expected-revision", "   ", "--operation-id", "op1", "--profile", str(disabled)], "--expected-revision must be a non-empty string"),
        (["bind", "--goal-id", "goal-dc-1", "--agent-id", "agent-dc-1", "--expected-revision", "none", "--operation-id", "op1", "--profile", str(disabled), "--after-cursor", "c1"], "--after-cursor is not valid for hook bind"),
    ]
    for extra, expected in cases:
        completed = _run_module("loopx.entrypoint", [*base, *extra], cwd=tmp_path)
        assert completed.returncode == 2, f"{extra} -> {completed.stderr or completed.stdout}"
        assert "Traceback" not in completed.stderr
        payload = json.loads(completed.stdout)
        assert payload["ok"] is False
        assert payload["schema_version"] == "decision_context_hook_error_v0"
        assert expected in payload["error"]

    # Valid read still succeeds cleanly.
    ok_read = _run_module(
        "loopx.entrypoint",
        [*base, "read", "--goal-id", "goal-dc-1", "--agent-id", "agent-dc-1"],
        cwd=tmp_path,
    )
    assert ok_read.returncode == 0, ok_read.stderr or ok_read.stdout
    assert json.loads(ok_read.stdout)["ok"] is True
