"""Verify bounded single-step continuation after a live-steered native wait Turn."""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
from typing import Any

from loopx.capabilities.native_chat import managed_goal_continuation as continuation
from loopx.chat_store import ChatSessionStore


def _unspent_wait_execution(goal_id: str, agent_id: str, todo_id: str, turn_key: str) -> dict[str, Any]:
    return {
        "schema_version": "loopx_turn_execution_v0",
        "ok": True,
        "execution_mode": "isolated-headless",
        "dry_run": False,
        "replayed": False,
        "status": "stopped",
        "result_kind": "wait",
        "quota_slot_spend_count": 0,
        "effects": {
            "host_invoked": True,
            "state_written": False,
            "quota_spent": False,
            "scheduler_acknowledged": False,
        },
        "receipt": {
            "schema_version": "loopx_turn_receipt_validation_v0",
            "turn_key": turn_key,
            "ok": True,
            "result_kind": "wait",
            "status": "stopped",
            "commit_eligibility": {
                "writeback": False,
                "quota_spend": False,
                "scheduler_ack": False,
            },
            "lineage": {"goal_id": goal_id, "agent_id": agent_id, "todo_id": todo_id},
        },
    }


def _real_quota_decision(tmp_path: Path) -> tuple[str, str, str, dict[str, Any]]:
    goal_id = "live-steer-wait-goal"
    agent_id = "worker"
    project = tmp_path / "project"
    project.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=project, check=True)
    runtime = tmp_path / "runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    registry = project / ".loopx" / "registry.json"

    def _cli(*args: str) -> dict[str, Any]:
        proc = subprocess.run(
            [sys.executable, "-m", "loopx.cli", "--format", "json", "--runtime-root", str(runtime), *args],
            cwd=project,
            capture_output=True,
            text=True,
            check=True,
        )
        return json.loads(proc.stdout)

    _cli(
        "bootstrap", "--project", str(project), "--goal-id", goal_id,
        "--objective", "Live-steered wait continuation test", "--no-global-sync",
    )
    _cli(
        "--registry", str(registry), "configure-goal", "--goal-id", goal_id,
        "--registered-agent", agent_id, "--execute",
    )
    added = _cli(
        "--registry", str(registry), "todo", "add", "--goal-id", goal_id, "--role", "agent",
        "--priority", "P1", "--claimed-by", agent_id, "--action-kind", "validate",
        "--required-capability", "filesystem_read", "--text", "Continue autonomous task", "--execute",
    )
    todo_id = str(added["todo_id"])
    decision = _cli(
        "--registry", str(registry), "quota", "should-run", "--goal-id", goal_id,
        "--agent-id", agent_id, "--runtime-profile", "codex_app_server", "--context-delivery", "off",
    )
    return goal_id, agent_id, todo_id, decision


def test_live_steered_wait_resumes_one_step_while_unsteered_wait_stops(tmp_path: Path) -> None:
    goal_id, agent_id, todo_id, real_decision = _real_quota_decision(tmp_path)
    store = ChatSessionStore(tmp_path / "chat")
    session = store.create_session(
        goal_id=goal_id,
        agent_id="codex",
        adapter_kind="codex_app_server",
        managed_agent_id=agent_id,
        managed_workspace_path=str(tmp_path.resolve()),
        channel_id=f"agent.{agent_id}",
        upstream_thread_id="thread-live-wait-1",
    )
    sid = session["session_id"]
    actor = {
        "schema_version": "loopx_managed_session_actor_v0",
        "session_id": sid,
        "agent_id": agent_id,
        "goal_id": goal_id,
    }
    base = "advancement.livewait"
    turn1, _ = store.create_turn(sid, client_turn_id=f"managed.{base}", message="work", origin="native_loopx")
    store.update_turn(
        sid,
        turn1["turn_id"],
        expected_statuses={"queued", "starting", "running"},
        status="completed",
        response={
            "schema_version": "loopx_chat_agent_response_v0",
            "message": "Answer",
            "native_loopx": _unspent_wait_execution(goal_id, agent_id, todo_id, "wait-turn-1"),
        },
    )
    store.release_active_turn(sid, turn1["turn_id"])

    # 1. Without a delivered live_steering ingress receipt, wait stops continuation immediately.
    op_without_steer = continuation._next_advancement(
        store,
        actor,
        base=base,
        todo_ids={todo_id},
        max_turns=3,
        decision_for=lambda _tid, _: real_decision,
    )
    assert op_without_steer is None

    # 2. Recording a canonical delivered live_steering ingress receipt for turn1 admits progress.1.
    store.create_ingress_receipt(
        sid,
        client_ingress_id="inbox." + "a" * 64,
        mode="live_steering",
        message="Quick question?",
        expected_turn_id=turn1["turn_id"],
    )
    store.update_ingress_receipt(
        sid,
        "inbox." + "a" * 64,
        status="delivered",
        active_turn_id=turn1["turn_id"],
    )
    op_with_steer = continuation._next_advancement(
        store,
        actor,
        base=base,
        todo_ids={todo_id},
        max_turns=3,
        decision_for=lambda _tid, _: real_decision,
    )
    assert op_with_steer == f"{base}.progress.1"

    # 3. If progress.1 also stops in wait WITHOUT a new live steer, continuation stops immediately (no spin loop).
    turn2, _ = store.create_turn(sid, client_turn_id=f"managed.{base}.progress.1", message="work", origin="native_loopx")
    store.update_turn(
        sid,
        turn2["turn_id"],
        expected_statuses={"queued", "starting", "running"},
        status="completed",
        response={
            "schema_version": "loopx_chat_agent_response_v0",
            "message": "Still waiting",
            "native_loopx": _unspent_wait_execution(goal_id, agent_id, todo_id, "wait-turn-2"),
        },
    )
    store.release_active_turn(sid, turn2["turn_id"])
    op_after_second_wait = continuation._next_advancement(
        store,
        actor,
        base=base,
        todo_ids={todo_id},
        max_turns=3,
        decision_for=lambda _tid, _: real_decision,
    )
    assert op_after_second_wait is None


def test_scheduled_turn_followups_does_not_hold_live_steered_wait_choice(tmp_path: Path) -> None:
    from loopx.control_plane.turn_driver.loop_controller import ScheduledTurnCheck, scheduled_turn_followups

    goal_id, agent_id, todo_id, decision = _real_quota_decision(tmp_path)
    actor = {"goal_id": goal_id, "agent_id": agent_id}
    base_exec = {
        **_unspent_wait_execution(goal_id, agent_id, todo_id, "choice-wait-1"),
        "agent_selection": {"host_invoked": True, "todo_id": todo_id},
    }
    ordinary = scheduled_turn_followups(decision, [ScheduledTurnCheck(base_exec)], actor=actor)
    assert ordinary == [{"exclude_todo_id": todo_id}]
    steered = scheduled_turn_followups(
        decision,
        [ScheduledTurnCheck({**base_exec, "live_steered_diversion": True})],
        actor=actor,
    )
    assert steered == [{}]
