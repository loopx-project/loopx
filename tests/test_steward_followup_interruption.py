"""A passing monitor check must not obscure a stranded native follow-up."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from loopx.capabilities.native_chat.steward_monitor_signals import rearm_exhausted_followup_if_needed
from loopx.capabilities.native_chat.steward_monitor_turns import (
    advancement_turn_id,
    is_exhausted_zero_write_followup_todo,
)
from loopx.capabilities.native_chat.steward_turn_common import native_steward_client_id
from loopx.control_plane.effect_program import SettlementIdentity


@pytest.fixture
def watch(tmp_path):
    actor = {"schema_version": "loopx_steward_managed_actor_v0", "goal_id": "steward-agent-example",
             "agent_id": "steward", "session_id": "manager"}
    todo = {"todo_id": "todo_followup", "task_class": "advancement_task", "status": "open",
            "claimed_by": "steward", "unblocks_todo_id": "todo_watch", "updated_at": "2026-01-01T00:00:00Z",
            "target_key": "steward-monitor-followup:todo_watch"}
    token = advancement_turn_id(todo)
    client = native_steward_client_id(actor, token)
    turn = {
        "origin": "native_loopx", "loopx_execution": True, "session_id": "manager",
        "turn_id": "interrupted", "client_turn_id": client, "status": "failed", "error_code": "server_restarted",
        "upstream_turn_id": "original", "delta_count": 2, "completed_at": "2026-01-01T00:00:10Z",
        "loopx_request": {"actor": actor, "work_kind": "native_turn", "todo_id": todo["todo_id"],
                          "turn_instance_id": token},
        "response": None,
    }
    events = []
    store = SimpleNamespace(
        turn_for_client=lambda sid, cid: turn if (sid, cid) == ("manager", client) else None,
        events_after=lambda *_: events,
    )
    controller = SimpleNamespace(store=store, coordination_runtime_root=tmp_path)
    updates = []
    leases = []

    def poll(manual=False):
        return rearm_exhausted_followup_if_needed(
            controller, actor=actor, monitor_todo={"todo_id": "todo_watch"},
            poll_turn_instance_id="manual-run-now.example" if manual else "monitor.example",
            read_todos=lambda _: [todo], allow_terminal_rearm=manual,
            acquire_lease=lambda _a, _t, key: leases.append(key) or {"lease": {"version": 1}},
            release_lease=lambda *_: {},
            run_command=lambda _, args: updates.append(args) or {"ok": True},
        )

    def journal(status, *, task="todo_followup", suffix=""):
        instance = token + suffix
        digest = ("c" if suffix else "a") * 64
        key = "sha256:" + digest
        identity = SettlementIdentity(goal_id=actor["goal_id"], agent_id="steward", todo_id=task, turn_instance_id=instance)
        row = {
            "schema_version": "loopx_turn_journal_v0", "goal_id": actor["goal_id"], "turn_key": key,
            "status": status, "host_attempt_count": 1, "completed_phases": [],
            "plan": {
                "turn_envelope": {"goal_id": actor["goal_id"], "agent_id": "steward",
                                  "action": {"selected_todo": {"todo_id": task}}},
                "transaction": {"turn_key": key, "turn_instance_id": instance,
                                "settlement_plan": {"schema_version": "quota_settlement_plan_v1",
                                                    "identity": identity.as_dict()}},
            },
        }
        if status == "failed":
            row.update(result_kind="host_failure", receipt={"turn_key": key, "failed_phase": "host_execute"},
                       host_failure={"schema_version": "loopx_turn_host_failure_v0", "kind": "contract_rejected",
                                     "attempt": 1, "retryable": False})
        path = tmp_path / "goals" / actor["goal_id"] / "turns" / (digest + ".json")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(row), encoding="utf-8")
        return key

    return SimpleNamespace(actor=actor, todo=todo, turn=turn, controller=controller, poll=poll, journal=journal,
                           events=events, updates=updates, leases=leases)


def test_restart_without_result_remains_held_until_positive_reconciliation(watch, tmp_path):
    assert not watch.poll() and not watch.poll(manual=True)
    watch.journal("in_progress")
    assert not watch.poll() and not watch.poll(manual=True)
    assert not watch.leases
    watch.journal("failed")
    assert not is_exhausted_zero_write_followup_todo(
        watch.controller.store, watch.actor, watch.todo, runtime_root=tmp_path, now=1767225612,
    )
    assert watch.poll()
    assert watch.leases == ["rearm-followup.monitor.example"]
    assert len(watch.updates) == 1 and "rearm-followup:monitor.example" in watch.updates[0]


def _refusal(watch):
    payload = {
        "schema_version": "loopx_turn_execution_v0", "ok": False, "mode": "run_once",
        "error_code": "goal_launch_not_allowed", "effects_scope": "current_invocation",
        "resume_turn_key": watch.journal("failed"),
        "effects": {"host_invoked": False, "state_written": None, "quota_spent": False, "scheduler_acknowledged": False},
    }
    watch.turn.update(status="completed", error_code=None, upstream_turn_id=None, delta_count=0,
                      response={"native_loopx": payload})
    watch.events.append({"kind": "native_loopx.result", "payload": payload})
    return payload


@pytest.mark.parametrize("change", [
    {"status": "done"}, {"claimed_by": "other"}, {"unblocks_todo_id": "other"},
    {"target_key": "steward-monitor-followup:other"}, {"task_class": "continuous_monitor"},
    {"todo_id": "replacement"}, {"note": "rearm-followup:faster"},
])
def test_recheck_current_owner_and_attempt_under_the_lease(watch, change):
    _refusal(watch)
    reads = iter([[watch.todo], [{**watch.todo, **change}]])
    released = []
    assert not rearm_exhausted_followup_if_needed(
        watch.controller, actor=watch.actor, monitor_todo={"todo_id": "todo_watch"},
        poll_turn_instance_id="slow", read_todos=lambda _: next(reads),
        acquire_lease=lambda *_: {"lease": {"version": 3}},
        release_lease=lambda _a, todo, lease: released.append((todo["todo_id"], lease["version"])),
        run_command=lambda *_: pytest.fail("stale attempt must not be re-armed"),
    )
    assert released == [("todo_followup", 3)]


def test_prelaunch_refusal_does_not_need_another_material_change(watch):
    _refusal(watch)
    assert watch.poll()
    assert len(watch.updates) == 1


@pytest.mark.parametrize("conflict", [
    "other_todo", "other_request", "host_started", "unresolved_replan", "committed_event",
    "context_handoff_receipt", "context_handoff_receipts", "prior_delivery", "moved_owner", "wrong_source",
    "other_client", "contradictory_event", "wrong_journal_key",
])
def test_positive_journal_alone_never_overrides_contrary_delivery_or_identity(watch, conflict):
    payload = _refusal(watch)
    if conflict == "other_todo":
        watch.journal("failed", task="todo_elsewhere")
    elif conflict == "other_request":
        watch.turn["loopx_request"]["todo_id"] = "todo_elsewhere"
    elif conflict == "host_started":
        payload["effects"]["host_invoked"] = True
    elif conflict == "unresolved_replan":
        watch.journal("in_progress", suffix=".replan")
    elif conflict == "other_client":
        watch.turn["client_turn_id"] = "different"
    elif conflict == "moved_owner":
        watch.todo["claimed_by"] = "other"
    elif conflict == "wrong_source":
        watch.todo["unblocks_todo_id"] = "elsewhere"
    elif conflict == "contradictory_event":
        watch.events[0]["payload"] = {"error_code": "different"}
    elif conflict == "wrong_journal_key":
        payload["resume_turn_key"] = "sha256:" + "d" * 64
    elif conflict == "prior_delivery":
        watch.events.append({"kind": "turn.completed", "payload": {"response": {"steward_owner_report_queued": True}}})
    elif conflict == "committed_event":
        watch.events.append({"kind": "native_loopx.result", "payload": {"status": "committed"}})
    else:
        receipt = {"status": "delivered"}
        watch.turn["response"][conflict] = receipt if conflict.endswith("receipt") else [receipt]
    assert not watch.poll() and not watch.poll(manual=True)
    assert not watch.leases


def test_manager_distinguishes_successful_poll_from_unknown_delivery(watch, tmp_path, monkeypatch):
    from loopx.capabilities.native_chat.steward_managed_mode import StewardManagedMode, bound_steward_managed_monitors
    from loopx.capabilities.native_chat.steward_monitor import StewardMonitor

    watch.journal("in_progress")
    binding = {"binding_id": "b1", "managed_actor": watch.actor}
    session = {"steward_context": {"binding_id": "b1"}}
    controller = watch.controller
    controller.store.root = tmp_path / "chat"
    controller.project_contexts = SimpleNamespace(
        conversation_bindings=SimpleNamespace(read=lambda: {"bindings": [binding]}),
    )
    source = {"todo_id": "todo_watch", "task_class": "continuous_monitor", "status": "open", "claimed_by": "steward",
              "target_key": "watch", "last_checked_at": "2026-01-01T01:00:00Z", "next_due_at": "2026-01-01T02:00:00Z"}
    monkeypatch.setattr(StewardManagedMode, "health", lambda *_: {"available": True, "goal_active": True})
    monkeypatch.setattr(StewardMonitor, "todos", lambda *_: [source, watch.todo])
    watch.turn["error"] = "private host diagnostic"

    def read():
        return bound_steward_managed_monitors(controller, session)["monitors"][0]

    monitor = read()
    assert monitor["last_checked_at"] == source["last_checked_at"]
    assert monitor["followup"] == {
        "todo_id": "todo_followup", "error_code": "server_restarted",
        "recovery_decision": {"action": "blocked", "reason": "host_outcome_unknown"},
    }
    assert "private host diagnostic" not in json.dumps(monitor)
    assert not watch.leases
    watch.todo["updated_at"] = "2026-01-01T02:10:00Z"
    assert "followup" not in read()
    watch.todo["updated_at"] = "2026-01-01T00:00:00Z"
    watch.journal("failed")
    assert "followup" not in read()
