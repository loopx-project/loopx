"""Qualify the leased Host supervisor across the native Codex startup boundary."""

from __future__ import annotations

import json
import os
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from loopx.control_plane.turn_driver.host_process_transport import run_host_process
from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime
from tests.test_codex_turn_completion import _cli
from tests.test_loopx_turn_codex_cli import _fake_codex
from tests.test_loopx_turn_driver import _turn_journal, _write_live_fixture


@pytest.mark.skipif(os.name == "nt", reason="POSIX owned process-group qualification")
@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_leased_codex_operation_startup_outlives_original_lease(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
) -> None:
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(
        tmp_path, provider=provider, handoff_mode="hard_lease",
    )
    executable, turn_log = _fake_codex(tmp_path)
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setenv("LOOPX_RELEASE_ROOT", str(Path(__file__).resolve().parents[2]))
    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    monkeypatch.setenv("FAKE_CODEX_LOG", str(turn_log))
    ttl = 16
    # Delay the native thread/start reply before any model Turn is sent.
    monkeypatch.setenv("FAKE_CODEX_BEFORE_SESSION_SLEEP", str(ttl + 2))
    selected = ["--goal-id", "loopx-turn-fixture", "--todo-id", "todo_fixture0001"]
    agent = ["--agent-id", "codex-fixture"]
    turn_id = "lease-startup-fixture"
    prefix = [
        sys.executable, "-m", "loopx.entrypoint", "--registry", str(registry),
        "--runtime-root", str(runtime), "--format", "json",
    ]
    claim_args = [
        "todo", "claim", *selected, *agent, "--claimed-by", "codex-fixture",
        "--claim-operation-id", "startup-claim", "--task-lease-idempotency-key", turn_id,
        "--ttl-seconds", str(ttl),
    ]
    argv = [
        *prefix, "turn", "run-once", *selected, *agent, "--host", "codex-cli",
        "--project", str(project), "--codex-operation-tools", "--codex-bin", str(executable),
        "--codex-model", "fixture-model", "--codex-reasoning-effort", "high",
            "--codex-sandbox", "read-only", "--timeout-seconds", "60", "--turn-instance-id", turn_id,
        "--validation-command-json", json.dumps([sys.executable, "-c", "pass"]),
        "--no-global-sync", "--execute",
    ]
    code, claim = _cli(registry, runtime, *claim_args)
    assert code == 0 and claim["ok"], claim
    lease = claim["lease"]
    delegated_lease = {
        "lease": lease,
        "ttl_seconds": ttl,
        "read_argv": [*prefix, *claim_args],
        "renew_argv": [
            *prefix, "task-lease", "renew", *selected, "--owner", "codex-fixture",
            "--idempotency-key", lease["idempotency_key"],
        ],
    }
    output: list[str] = []
    observed = run_host_process(
        argv, project=project, input_text="", timeout_seconds=75,
        delegated_lease=delegated_lease, on_stdout=output.append,
    )
    assert observed["outcome"] == "exited" and observed["output_complete"], observed
    result = json.loads("".join(output))
    assert result["ok"] and result["status"] == "committed", result
    assert datetime.now(UTC) >= datetime.fromisoformat(lease["expires_at"])
    assert len(turn_log.read_text().splitlines()) == 1
    journal = _turn_journal(runtime)
    assert journal["writeback"]["classification"] == "fixture_progress"
    assert "quota_spend" in journal["completed_phases"]

    code, readback = _cli(registry, runtime, "task-lease", "inspect", *selected)
    assert code == 0, readback
    renewed = readback["lease"]
    for field in ("owner", "idempotency_key", "lease_epoch"):
        assert renewed[field] == lease[field]
    assert renewed["version"] > lease["version"]
