"""Tests for automatic same-generation hard task-lease maintenance during long Turns."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from loopx.cli import main as cli_main
from loopx.control_plane.todos.mutation_api import add_goal_todo
from loopx.control_plane.turn_driver import turn_lease_renewal
from loopx.control_plane.turn_driver.turn_lease_renewal import (
    TurnTaskLeaseMaintainer,
    build_turn_lease_maintainer,
)
from tests.control_plane.host_process_fixture import write_python_host_fixture
from tests.test_codex_turn_completion import _cli, _write_live_fixture, isolate_sqlite_runtime


def _setup_leased_fixture(
    tmp_path: Path,
    monkeypatch,
    *,
    result_kind: str,
    ttl_seconds: int = 3,
    sleep_seconds: float = 2.4,
) -> tuple[Path, Path, Path, str, Path, list[str]]:
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider="sqlite", handoff_mode="hard_lease")
    added = add_goal_todo(
        registry_path=registry,
        goal_id="loopx-turn-fixture",
        text="Complete long-running fixture step under short hard lease",
        role="agent",
        task_class="advancement_task",
        action_kind="delivery_step",
        claimed_by="codex-fixture",
        agent_id="codex-fixture",
        validation_command_json=None
        if result_kind == "validated_progress"
        else json.dumps([sys.executable, "-c", "raise SystemExit(0)"]),
    )
    todo_id = added["todo_id"]
    code, claim = _cli(
        registry,
        runtime,
        "todo",
        "claim",
        "--goal-id",
        "loopx-turn-fixture",
        "--todo-id",
        todo_id,
        "--agent-id",
        "codex-fixture",
        "--claimed-by",
        "codex-fixture",
        "--ttl-seconds",
        str(ttl_seconds),
    )
    assert code == 0, claim
    binary = write_python_host_fixture(
        tmp_path / "slow-fake-codex",
        f"""#!/usr/bin/env python3
import json, pathlib, re, sys, time
args = sys.argv[1:]
prompt = sys.stdin.read()
turn_key = re.search(r'"turn_key":"([^"]+)"', prompt).group(1)
time.sleep({sleep_seconds!r})
print(json.dumps({{"type": "thread.started", "thread_id": "session-fixture-renew"}}), flush=True)
output_path = pathlib.Path(args[args.index("--output-last-message") + 1])
output_path.write_text(json.dumps({{
    "schema_version": "loopx_turn_result_v0",
    "turn_key": turn_key,
    "result_kind": {result_kind!r},
    "completed_phases": ["host_execute", "typed_result"],
    "classification": "short_ttl_renewal_fixture",
    "recommended_action": "Continue or finish fixture work.",
    "next_action": "Stop after verified fixture settlement." if {result_kind!r} == "validated_completion" else "Continue.",
    "delivery_batch_scale": "single_surface",
    "delivery_outcome": "outcome_progress",
    "vision_unchanged_reason": "Fixture vision unchanged.",
    "summary": "Completed host work across the initial lease threshold.",
    "work_evidence": ["artifact:slow-fixture"],
    "validation_evidence": ["check:slow-fixture"],
}}), encoding="utf-8")
""",
    )
    codex_home = tmp_path / "codex-home"
    codex_home.mkdir()
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setenv("LOOPX_RELEASE_ROOT", str(Path(__file__).resolve().parents[1]))
    validator = [sys.executable, "-c", "raise SystemExit(0)"]
    argv = [
        "turn",
        "run-once",
        "--goal-id",
        "loopx-turn-fixture",
        "--agent-id",
        "codex-fixture",
        "--todo-id",
        todo_id,
        "--host",
        "codex-cli",
        "--project",
        str(project),
        "--codex-bin",
        str(binary),
        "--codex-model",
        "fixture-model",
        "--codex-reasoning-effort",
        "high",
        "--codex-sandbox",
        "read-only",
        "--validation-command-json",
        json.dumps(validator),
        "--execute",
    ]
    return project, runtime, registry, todo_id, binary, argv


def test_turn_task_lease_maintainer_unit_behavior(tmp_path, monkeypatch):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    project, runtime, registry = _write_live_fixture(tmp_path, provider="sqlite", handoff_mode="hard_lease")
    todo_id = add_goal_todo(
        registry_path=registry,
        goal_id="loopx-turn-fixture",
        text="Unit test lease maintainer",
        role="agent",
        task_class="advancement_task",
        action_kind="delivery_step",
        claimed_by="codex-fixture",
        agent_id="codex-fixture",
    )["todo_id"]
    assert build_turn_lease_maintainer(
        execute=False, registry_path=registry, runtime_root=runtime, goal_id="loopx-turn-fixture",
        todo_id=todo_id, agent_id="codex-fixture", lease_epoch=1,
        lease_proof={"idempotency_key": "k", "expected_version": 1},
    ) is None
    assert build_turn_lease_maintainer(
        execute=True, registry_path=registry, runtime_root=runtime, goal_id="loopx-turn-fixture",
        todo_id="", agent_id="codex-fixture", lease_epoch=1,
        lease_proof={"idempotency_key": "k", "expected_version": 1},
    ) is None

    now = datetime(2026, 11, 30, 12, 0, 0, tzinfo=timezone.utc)
    mono = [100.0]
    renew_calls: list[dict[str, Any]] = []
    renewed_versions: list[int] = []

    def fake_inspect(**kwargs):
        return {
            "ok": True,
            "active": True,
            "lease": {
                "owner": "codex-fixture",
                "idempotency_key": "lease-key-1",
                "lease_epoch": 2,
                "version": 1,
                "acquire_ttl_seconds": 90,
                "expires_at": (now + timedelta(seconds=60)).isoformat(),
            },
        }

    def fake_renew(**kwargs):
        renew_calls.append(kwargs)
        return {"ok": True, "lease": {"version": 2}}

    monkeypatch.setattr(turn_lease_renewal, "inspect_task_lease", fake_inspect)
    monkeypatch.setattr(turn_lease_renewal, "renew_task_lease", fake_renew)

    proof = {"idempotency_key": "lease-key-1", "expected_version": 1}
    maintainer = TurnTaskLeaseMaintainer(
        registry_path=registry, runtime_root=runtime, goal_id="loopx-turn-fixture", todo_id=todo_id,
        agent_id="codex-fixture", initial_lease_epoch=2, lease_proof=proof,
        on_renewed=renewed_versions.append, check_interval_seconds=30.0,
        monotonic_clock=lambda: mono[0], utc_now=lambda: now,
    )
    # Remaining 60s > 90/3 (30s): no renewal.
    assert maintainer.maintain(force=True) is False
    assert renew_calls == []

    # Throttled within 30s even when remaining drops below ttl/3.
    monkeypatch.setattr(turn_lease_renewal, "inspect_task_lease", lambda **kwargs: {
        "ok": True, "active": True, "lease": {
            "owner": "codex-fixture", "idempotency_key": "lease-key-1", "lease_epoch": 2,
            "version": 1, "acquire_ttl_seconds": 90, "expires_at": (now + timedelta(seconds=20)).isoformat(),
        },
    })
    mono[0] = 110.0
    assert maintainer.maintain() is False
    assert renew_calls == []

    # Past throttle: renews same-generation and updates expected_version + callback.
    mono[0] = 131.0
    assert maintainer.maintain() is True
    assert len(renew_calls) == 1
    assert renew_calls[0]["expected_version"] == 1
    assert renew_calls[0]["ttl_seconds"] == 90
    assert maintainer.lease_proof["expected_version"] == 2
    assert proof["expected_version"] == 1
    assert renewed_versions == [2]

    # Epoch mismatch must not renew.
    monkeypatch.setattr(turn_lease_renewal, "inspect_task_lease", lambda **kwargs: {
        "ok": True, "active": True, "lease": {
            "owner": "codex-fixture", "idempotency_key": "lease-key-1", "lease_epoch": 3,
            "version": 2, "acquire_ttl_seconds": 90, "expires_at": (now + timedelta(seconds=20)).isoformat(),
        },
    })
    assert maintainer.maintain(force=True) is False
    assert len(renew_calls) == 1


@pytest.mark.parametrize("result_kind", ["validated_progress", "validated_completion"])
def test_codex_cli_turn_automatically_renews_short_ttl_hard_lease(tmp_path, monkeypatch, capsys, result_kind):
    monkeypatch.setattr(turn_lease_renewal, "DEFAULT_LEASE_CHECK_INTERVAL_SECONDS", 0.2)
    _, runtime, registry, todo_id, _, argv = _setup_leased_fixture(
        tmp_path, monkeypatch, result_kind=result_kind, ttl_seconds=3, sleep_seconds=2.4,
    )
    exit_code = cli_main(["--registry", str(registry), "--runtime-root", str(runtime), "--format", "json", *argv])
    payload = json.loads(capsys.readouterr().out)
    assert exit_code == 0, payload
    assert payload["ok"] is True, payload
    assert payload["status"] == "committed", payload
    assert payload["result_kind"] == result_kind, payload
    if result_kind == "validated_progress":
        code, inspected = _cli(registry, runtime, "task-lease", "inspect", "--goal-id", "loopx-turn-fixture", "--todo-id", todo_id)
        assert code == 0 and inspected["active"] is True, inspected
        assert inspected["lease"]["version"] >= 2, inspected
        assert inspected["lease"]["lease_epoch"] == 1, inspected
