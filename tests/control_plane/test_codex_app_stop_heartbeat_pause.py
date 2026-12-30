"""Codex App Stop (`turn_aborted` / `interrupted`) pauses the next managed heartbeat wake."""

from __future__ import annotations

from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import sqlite3
from typing import Any

import pytest

from loopx.rollout_event_log import load_rollout_events, rollout_event_log_path
from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime
from tests.control_plane.test_quota_settlement_cli import (
    AGENT_ID,
    GOAL_ID,
    TODO_ID,
    _spend_run_count,
    _write_fixture,
)
from tests.managed_effect_runtime_fixture import (
    capture_disposable_effect_runtimes,
    stop_disposable_effect_runtimes,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_T0 = "2026-12-17T09:35:16.000Z"
_T1 = "2026-12-17T10:15:36.000Z"
_T2 = "2026-12-17T10:15:47.000Z"
_T3 = "2026-12-17T10:20:00.000Z"


@pytest.fixture(scope="module", autouse=True)
def _module_sqlite_runtime(tmp_path_factory: pytest.TempPathFactory):
    runtime_tmp = tmp_path_factory.mktemp("codex-stop-pause-runtime")
    mp = pytest.MonkeyPatch()
    isolate_sqlite_runtime(runtime_tmp, mp)
    try:
        yield
    finally:
        captured = capture_disposable_effect_runtimes(runtime_tmp)
        mp.undo()
        stop_disposable_effect_runtimes(runtime_tmp, captured)


def _run_cli(
    registry_path: Path,
    runtime: Path,
    *args: str,
    raw_guard: bool = True,
) -> tuple[int, dict[str, Any]]:
    from loopx.cli import main as cli_main

    if raw_guard and args[:2] == ("quota", "should-run") and "--context-delivery" not in args:
        args = (*args, "--context-delivery", "off")
    argv = [
        "--registry",
        str(registry_path),
        "--runtime-root",
        str(runtime),
        "--format",
        "json",
        *args,
    ]
    buffer = io.StringIO()
    previous_cwd = Path.cwd()
    os.chdir(_REPO_ROOT)
    try:
        with redirect_stdout(buffer):
            rc = cli_main(argv)
    finally:
        os.chdir(previous_cwd)
    return rc, json.loads(buffer.getvalue())


def _write_codex_rollout(
    codex_home: Path,
    *,
    thread_id: str,
    records: list[dict[str, Any]],
) -> Path:
    sessions = codex_home / "sessions" / "2026" / "12" / "17"
    sessions.mkdir(parents=True, exist_ok=True)
    rollout = sessions / f"rollout-{thread_id}.jsonl"
    lines = [
        {"timestamp": _T0, "type": "session_meta", "payload": {"id": thread_id, "model_provider": "openai"}},
        *records,
    ]
    rollout.write_text(
        "".join(json.dumps(row) + "\n" for row in lines),
        encoding="utf-8",
    )
    db_path = codex_home / "state_1.sqlite"
    conn = sqlite3.connect(db_path)
    try:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS threads ("
            "id TEXT PRIMARY KEY, rollout_path TEXT, archived INTEGER DEFAULT 0)"
        )
        conn.execute(
            "INSERT OR REPLACE INTO threads (id, rollout_path, archived) VALUES (?, ?, 0)",
            (thread_id, str(rollout)),
        )
        conn.commit()
    finally:
        conn.close()
    return rollout


def _event(kind: str, *, timestamp: str = _T0, **payload: Any) -> dict[str, Any]:
    return {"timestamp": timestamp, "type": "event_msg", "payload": {"type": kind, **payload}}


def _start(turn_id: str, trigger: str, *, timestamp: str = _T2) -> dict[str, Any]:
    return _event(
        "task_started",
        timestamp=timestamp,
        turn_id=turn_id,
        turn_attribution={"turn_id": turn_id, "turn_trigger": trigger},
    )


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("carry_todo_id", [False, True], ids=["unbound-wake", "carried-todo-id"])
def test_codex_app_stop_pauses_next_scheduled_wake_and_preserves_unsettled_recovery_until_resume(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    carry_todo_id: bool,
) -> None:
    _, runtime, registry = _write_fixture(tmp_path, provider=provider)
    codex_home = tmp_path / ".codex"
    thread_id = "codex-thread-stop-10957"
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setenv("CODEX_THREAD_ID", thread_id)

    # Turn 1: scheduled heartbeat admits and binds a Todo, leaving an unsettled receipt.
    _write_codex_rollout(
        codex_home,
        thread_id=thread_id,
        records=[_start("host-turn-1", "automation_heartbeat_scheduled", timestamp=_T0)],
    )
    guard = ("quota", "should-run", "--codex-app", "--goal-id", GOAL_ID, "--agent-id", AGENT_ID)
    rc, first = _run_cli(
        registry, runtime, *guard, "--turn-instance-id", "owed-original", "--todo-id", TODO_ID,
    )
    assert rc == 0 and first["should_run"] is True and first["heartbeat_receipt"]["closeout_required"], first
    effect = first["heartbeat_receipt"]["settlement_identity"]["effect_id"]

    # User presses Stop in Codex App -> turn_aborted (interrupted), then automation immediately wakes.
    _write_codex_rollout(
        codex_home,
        thread_id=thread_id,
        records=[
            _start("host-turn-1", "automation_heartbeat_scheduled", timestamp=_T0),
            _event("turn_aborted", timestamp=_T1, turn_id="host-turn-1", reason="interrupted"),
            _start("host-turn-2", "automation_heartbeat_scheduled", timestamp=_T2),
        ],
    )
    wake_args = (*guard, "--turn-instance-id", "wake-after-stop")
    if carry_todo_id:
        wake_args = (*wake_args, "--todo-id", TODO_ID)

    for attempt in range(2):
        rc, paused = _run_cli(registry, runtime, *wake_args)
        assert rc == 0, paused
        assert paused["should_run"] is False, paused
        assert paused["decision"] == "skip", paused
        assert paused["state"] == "paused", paused
        assert paused["effective_action"] == "quota_skip", paused
        assert paused["pause_cause"] == "host_turn_interrupted", paused
        assert "unsettled_host_turn_recovery" not in paused, paused
        assert paused["host_turn_interrupt"]["status"] == "interrupted"
        assert paused["host_turn_interrupt"]["abort_reason"] == "interrupted"
        assert paused["host_turn_interrupt"]["aborted_at"] == _T1
        serialized = json.dumps(paused)
        assert str(codex_home) not in serialized
        assert thread_id not in serialized

        hint = paused["scheduler_hint"]
        assert hint["action"] == "stop_until_explicit_resume", hint
        assert hint["cadence_class"] == "host_turn_interrupted", hint
        assert hint["reason_code"] == "host_turn_interrupted", hint
        app = hint["app_automation"]
        assert app["host_action"] == "pause_or_delete_current_heartbeat", app
        assert app["host_tool"] == "automation_update", app
        assert app["host_action_required"] is True, app
        assert app["ack_required"] is False, app
        assert app["no_spend_for_host_action"] is True, app

        liveness = paused["automation_liveness"]
        assert liveness["keep_active"] is False, liveness
        assert liveness["pause_allowed"] is True, liveness
        assert liveness["automation_action"] == "stop_host_turn_interrupted", liveness

        receipt = paused["heartbeat_receipt"]
        assert not receipt.get("closeout_required"), receipt
        assert "settlement_identity" not in receipt, receipt
        assert receipt["status"] == ("committed" if attempt == 0 else "replayed"), receipt

    # The paused wake must not fabricate debt or consume unsettled-recovery allowance.
    log = rollout_event_log_path(runtime, GOAL_ID)
    pause_events = [e for e in load_rollout_events(log) if e.get("run_id") == "wake-after-stop"]
    assert len(pause_events) == 1
    assert pause_events[0]["details"]["should_run"] is False
    assert not pause_events[0]["details"].get("closeout_required")
    assert _spend_run_count(runtime) == 0

    # Manual user message (composer turn) resumes cleanly and recovers the original unsettled turn.
    _write_codex_rollout(
        codex_home,
        thread_id=thread_id,
        records=[
            _start("host-turn-1", "automation_heartbeat_scheduled", timestamp=_T0),
            _event("turn_aborted", timestamp=_T1, turn_id="host-turn-1", reason="interrupted"),
            _start("host-turn-2", "automation_heartbeat_scheduled", timestamp=_T2),
            _event("task_complete", timestamp=_T2, turn_id="host-turn-2"),
            _start("host-turn-3", "composer", timestamp=_T3),
        ],
    )
    rc, resumed = _run_cli(registry, runtime, *guard, "--turn-instance-id", "manual-resume")
    assert rc == 0 and resumed["should_run"] is True, resumed
    debt = resumed["unsettled_host_turn_recovery"]
    assert debt["prior_turn_instance_id"] == "owed-original"
    assert debt["settlement_effect_id"] == effect
    assert debt["admissions_without_progress"] == 0, debt


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("owner_goal, owner_agent, shared", [
    (GOAL_ID, "peer", False),
    ("other-goal", AGENT_ID, False),
    ("other-goal", AGENT_ID, True),
])
def test_stop_respects_thread_ownership_across_goals_and_agents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str,
    owner_goal: str, owner_agent: str, shared: bool,
) -> None:
    from loopx.thread_agent_binding import bind_thread_agent_in_registry

    _, runtime, registry = _write_fixture(tmp_path, provider=provider)
    thread = "peer-thread"
    raw = json.loads(registry.read_text())
    if owner_goal == GOAL_ID:
        raw["goals"][0]["coordination"]["registered_agents"].append(owner_agent)
    else:
        raw["goals"].append({**raw["goals"][0], "id": owner_goal, "state_file": "other.md"})
    registry.write_text(json.dumps(raw))
    owners = [(owner_goal, owner_agent)]
    if shared:
        owners.insert(0, (GOAL_ID, AGENT_ID))
    for goal, agent in owners:
        assert bind_thread_agent_in_registry(
            registry_path=registry, goal_id=goal, host_surface="codex-app",
            thread_id=thread, agent_id=agent, execute=True,
        )["written"]
    home = tmp_path / ".codex"
    monkeypatch.setenv("CODEX_HOME", str(home))
    guard = ("quota", "should-run", "--codex-app", "--goal-id", GOAL_ID, "--agent-id")
    monkeypatch.setenv("CODEX_THREAD_ID", thread)
    _write_codex_rollout(home, thread_id=thread, records=[
        _start("prior", "composer", timestamp=_T0),
        _event("turn_aborted", timestamp=_T1, turn_id="prior", reason="interrupted"),
        _start("wake", "automation_heartbeat_scheduled"),
    ])

    def assert_paused(agent: str, wake: str) -> None:
        rc, paused = _run_cli(registry, runtime, *guard, agent, "--turn-instance-id", wake)
        assert rc == 0 and paused["should_run"] is False and paused["pause_cause"] == "host_turn_interrupted"
        assert "unsettled_host_turn_recovery" not in paused
        assert _spend_run_count(runtime) == 0

    if shared:
        assert_paused(AGENT_ID, "idle-wake")

    monkeypatch.setenv("CODEX_THREAD_ID", "original-thread")
    rc, first = _run_cli(registry, runtime, *guard, AGENT_ID, "--turn-instance-id", "original", "--todo-id", TODO_ID)
    assert rc == 0 and first["should_run"], first
    effect = first["heartbeat_receipt"]["settlement_identity"]["effect_id"]

    monkeypatch.setenv("CODEX_THREAD_ID", thread)
    if shared:
        assert_paused(AGENT_ID, "owed-wake")
        return
    if owner_goal == GOAL_ID:
        assert_paused(owner_agent, "peer-wake")
    for status in ("committed", "replayed"):
        rc, result = _run_cli(registry, runtime, *guard, AGENT_ID, "--turn-instance-id", "retry")
        assert rc == 0 and "host_turn_interrupt" not in result
        assert result["heartbeat_receipt"]["status"] == status
        assert result["unsettled_host_turn_recovery"]["settlement_effect_id"] == effect
        assert result["normal_delivery_allowed"] is False
    assert _spend_run_count(runtime) == 0


def test_reenabled_automation_after_completed_stop_pause_wake_resumes_without_looping(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, runtime, registry = _write_fixture(tmp_path, provider="sqlite")
    codex_home = tmp_path / ".codex"
    thread_id = "codex-thread-unpause-ui"
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setenv("CODEX_THREAD_ID", thread_id)

    # Turn 2 completed after pausing the automation; user later re-enables the automation in Codex App UI.
    _write_codex_rollout(
        codex_home,
        thread_id=thread_id,
        records=[
            _start("host-turn-1", "automation_heartbeat_scheduled", timestamp=_T0),
            _event("turn_aborted", timestamp=_T1, turn_id="host-turn-1", reason="interrupted"),
            _start("host-turn-2", "automation_heartbeat_scheduled", timestamp=_T2),
            _event("task_complete", timestamp=_T2, turn_id="host-turn-2"),
            _start("host-turn-3", "automation_heartbeat_scheduled", timestamp=_T3),
        ],
    )
    rc, payload = _run_cli(
        registry, runtime,
        "quota", "should-run", "--codex-app", "--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
        "--turn-instance-id", "ui-unpause-wake", "--todo-id", TODO_ID,
    )
    assert rc == 0 and payload["should_run"] is True, payload
    assert payload.get("pause_cause") is None


def test_stop_pause_respects_host_surface_goal_stop_precedence_and_thread_binding(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, runtime, registry = _write_fixture(tmp_path, provider="sqlite")
    codex_home = tmp_path / ".codex"
    thread_id = "codex-thread-other"
    monkeypatch.setenv("CODEX_HOME", str(codex_home))
    monkeypatch.setenv("CODEX_THREAD_ID", thread_id)
    _write_codex_rollout(
        codex_home,
        thread_id=thread_id,
        records=[
            _start("host-turn-1", "automation_heartbeat_scheduled", timestamp=_T0),
            _event("turn_aborted", timestamp=_T1, turn_id="host-turn-1", reason="interrupted"),
            _start("host-turn-2", "automation_heartbeat_scheduled", timestamp=_T2),
        ],
    )

    # 1. Non-Codex-App host surface is unaffected by Codex App rollout state.
    rc, generic = _run_cli(
        registry, runtime,
        "quota", "should-run", "--runtime-profile", "generic_cli",
        "--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
        "--turn-instance-id", "generic-turn", "--todo-id", TODO_ID,
    )
    assert rc == 0 and generic["should_run"] is True, generic

    # 2. Explicit codex-app thread binding to a different thread prevents cross-thread pause.
    raw_registry = json.loads(registry.read_text(encoding="utf-8"))
    raw_registry["goals"][0].setdefault("coordination", {})["thread_agent_bindings"] = [
        {"agent_id": AGENT_ID, "host_surface": "codex-app", "thread_id": "codex-thread-bound"},
    ]
    registry.write_text(json.dumps(raw_registry, indent=2) + "\n", encoding="utf-8")
    rc, unbound = _run_cli(
        registry, runtime,
        "quota", "should-run", "--codex-app",
        "--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
        "--turn-instance-id", "other-thread-turn", "--todo-id", TODO_ID,
    )
    assert rc == 0 and unbound["should_run"] is True, unbound

    # 3. Goal-level stop takes precedence over host_turn_interrupted even on the bound thread.
    raw_registry["goals"][0]["coordination"]["thread_agent_bindings"][0]["thread_id"] = thread_id
    registry.write_text(json.dumps(raw_registry, indent=2) + "\n", encoding="utf-8")
    rc, stopped = _run_cli(
        registry, runtime, "goal-lifecycle", "--goal-id", GOAL_ID,
        "--operation", "stop", "--actor-kind", "owner", "--execute",
    )
    assert rc == 0 and stopped["written"] is True, stopped
    rc, goal_stopped = _run_cli(
        registry, runtime,
        "quota", "should-run", "--codex-app",
        "--goal-id", GOAL_ID, "--agent-id", AGENT_ID,
        "--turn-instance-id", "stopped-precedence-turn",
    )
    assert rc == 0 and goal_stopped["should_run"] is False, goal_stopped
    assert goal_stopped["pause_cause"] == "goal_stopped", goal_stopped
    assert goal_stopped["scheduler_hint"]["reason_code"] == "goal_stopped", goal_stopped
