"""An enrolled ordinary watch runs once, independently of dedicated model-free watches."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from loopx.agent_registry import load_goal_from_registry
from loopx.capabilities.native_chat import managed_goal_continuation as continuation, managed_watch
from loopx.capabilities.native_chat.steward_managed_mode import ManagedSessionTurn
from loopx.capabilities.native_chat.steward_monitor import StewardMonitor, pump_steward_monitors
from loopx.chat_runtime import ChatRuntimeController
from loopx.chat_store import ChatSessionStore
from tests.control_plane.canonical_authority_fixture import isolate_sqlite_runtime
from tests.test_native_steward_managed_mode import original, storage
from tests.test_native_steward_private import steward, finish  # noqa: F401
from tests.test_native_steward_turn_host import cli


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("lock_timeout", [False, True])
def test_watch_uses_one_read_only_turn_and_preserves_the_owner_interval(
    steward, tmp_path, monkeypatch, provider, lock_timeout,
):
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    store, runtime, _, _, binding, capture, _ = steward
    initial, managed = original(steward)
    storage(runtime, provider)
    plan = managed.prepare(binding["binding_id"], session_id=initial)["plan"]
    employee = managed.prepare(binding["binding_id"], session_id=initial,
        expected_plan_id=plan["plan_id"], execute=True)["actor"]
    goal, agent = employee["goal_id"], "worker"
    registry = json.loads(runtime.registry_path.read_text())
    current = next(g for g in registry["goals"] if g["id"] == goal)
    current["coordination"]["registered_agents"].append(agent)
    runtime.registry_path.write_text(json.dumps(registry))
    workspace = Path(load_goal_from_registry(runtime.registry_path, goal)["repo"])
    fake = Path(runtime.codex_bin)
    answer = {"result_kind": "wait", "classification": "review", "summary": "No new independent evidence.",
              "next_action": "Wait for the next observation."}
    fake.write_text(fake.read_text().replace('"message": "Runtime response."', '"message": ' + repr(json.dumps(answer))))
    session = runtime.open_session(goal_id=goal, agent_id="codex", work_dir=workspace,
        objective="Inspect the release history", channel_id=f"goal.{goal}", mode="new", managed_agent_id=agent)[0]
    sid = session["session_id"]
    cli(runtime, "automation-cadence", "--goal-id", goal, "--agent-id", agent, "--min-interval-minutes", "720",
        "--expected-revision", "0", "--owner-reference", "fixture-owner", "--execute")
    item = cli(runtime, "todo", "add", "--goal-id", goal, "--role", "agent",
        "--text", "Check for new release evidence at the registered interval.", "--claimed-by", agent,
        "--task-class", "continuous_monitor", "--target-key", "project-review", "--watch-only", "--cadence", "12h",
        "--next-due-at", (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat(), "--execute")
    service = ManagedSessionTurn(runtime)
    service.configure_continuation(sid, agent_id=agent, continue_goal=True)
    actor = service._request(sid, agent, "preview")["actor"]
    row = next(t for t in StewardMonitor(runtime).todos(actor) if t["todo_id"] == item["todo_id"])
    source = managed_watch.watch_source(row, agent)
    before = capture.read_bytes()
    if lock_timeout:
        from loopx.capabilities.native_chat import managed_retry
        from loopx.capabilities.native_chat.steward_monitor_pump import clear_steward_monitor_check_hints
        from loopx.cli_commands import turn as turn_cli

        def locked(*args, print_payload, **kwargs):
            print_payload({
                "schema_version": "loopx_turn_execution_v0", "mode": "run_once", "ok": False,
                "error_code": "lock_acquire_timeout", "effects_scope": "current_invocation",
                "effects": {"host_invoked": False, "state_written": False, "quota_spent": False,
                            "scheduler_acknowledged": False},
            })
            return 1

        # Keep the actual Chat queue, worker, persisted events, decisions and lock recovery.
        with monkeypatch.context() as patch:
            patch.setattr(turn_cli, "handle_turn_command", locked)
            first, = pump_steward_monitors(runtime)
            failed = finish(runtime, first)
            assert failed["response"]["native_loopx"]["error_code"] == "lock_acquire_timeout"
            clear_steward_monitor_check_hints(runtime, sid)
            assert not pump_steward_monitors(runtime)
            assert continuation.continuation_status(runtime, store.load_session(sid))["state"] == "admission_failed"
        clear_steward_monitor_check_hints(runtime, sid)
        monkeypatch.setattr(managed_retry, "timestamp_age_at_least", lambda *a, **kw: True)
    earliest = datetime.now(timezone.utc) + timedelta(hours=12)
    turns = pump_steward_monitors(runtime)
    assert len(turns) == 1
    result = finish(runtime, turns[0])
    assert result["status"] == "completed", result
    if lock_timeout:
        assert result["client_turn_id"] == failed["client_turn_id"] + ".precommit-retry"
        assert store.load_turn(sid, failed["turn_id"]) == failed
    native = result["response"]["native_loopx"]
    assert result["session_id"] == sid, result["loopx_request"]
    assert "result_kind" in native, (native.keys(), native.get("status"), native.get("reason"), result["response"].get("message"))
    assert native["result_kind"] == "wait" and native["effects"]["state_written"] is False
    assert result["loopx_request"]["registered_watch"] == source
    starts = [json.loads(s) for s in capture.read_bytes()[len(before):].splitlines() if json.loads(s)["method"] == "turn/start"]
    assert len(starts) == 1
    assert starts[0]["params"]["sandboxPolicy"] == {"type": "readOnly", "networkAccess": False}
    after = capture.read_bytes()
    runtime.close()
    with closing(ChatRuntimeController(store=ChatSessionStore(store.root.parent), codex_bin=runtime.codex_bin,
            registry_path=runtime.registry_path, project_contexts=runtime.project_contexts)) as restarted:
        assert not pump_steward_monitors(restarted)
        status = continuation.continuation_status(restarted, restarted.store.load_session(sid))
        assert status["state"] == "scheduled"
        assert status["next_eligible_at_ms"] >= int(earliest.timestamp() * 1000)
        operation, due = managed_watch.observation_window(restarted.store, actor, source)
        assert operation is None and due >= earliest
        assert capture.read_bytes() == after
        # A nonterminal, failed, foreign or effectful observation cannot authorize another model call.
        untrusted = Mock()
        for replacement in (
            {"status": "running"}, {"status": "failed"}, {"loopx_request": {}},
            {"response": {"native_loopx": {**native, "replayed": True}}},
            {"response": {"native_loopx": {**native, "effects": {**native["effects"], "quota_spent": True}}}},
        ):
            untrusted.turn_for_client.return_value = {**result, **replacement}
            assert managed_watch.observation_window(untrusted, actor, source) == (None, None)
        monkeypatch.setattr(managed_watch, "now_utc", lambda: due)
        second, _ = managed_watch.observation_window(restarted.store, actor, source)
        assert second and "managed." + second != result["client_turn_id"]
        monkeypatch.setattr(managed_watch, "now_utc", lambda: due + timedelta(hours=72))
        assert managed_watch.observation_window(restarted.store, actor, source) == (second, None)


@pytest.mark.parametrize("change", [
    {"status": "done"}, {"watch_only": False}, {"claimed_by": "peer"}, {"resume_ready": False},
    {"next_due_at": "2099-01-01T00:00:00Z"}, {"next_due_at": "2024-02-01T00:00:00Z"},
    {"target_key": "other"}, {"target_key": "managed-session-watch.original"},
    {"target_key": "steward-portfolio-watch"}, {"target_key": "cadence_example"},
    {"action_kind": "local_runtime_observe"}, {"action_kind": "generate_periodic_report"},
])
def test_stale_foreign_or_dedicated_watch_does_not_start_a_managed_model_turn(monkeypatch, change):
    service, monitor = Mock(), Mock()
    service.store.load_session.return_value = {}
    service.store.turn_for_client.return_value = None
    actor = {"session_id": "original", "goal_id": "goal", "agent_id": "worker"}
    selected = {"todo_id": "todo_watch", "claimed_by": "worker", "task_class": "continuous_monitor",
                "target_key": "example", "status": "open", "next_due_at": "2024-01-01T00:00:00Z"}
    monitor.todos.return_value = [{**selected, "cadence": "12h", "watch_only": True, **change}]
    guard = {"should_run": True, "effective_action": "normal_run", "selected_todo": selected,
             "automation_cadence_readback": {"eligibility": {"state": "eligible", "eligible_now": True}}}
    monkeypatch.setattr(continuation, "_should_run_guard", lambda *a, **kw: guard)
    assert continuation.advance_idle_session(service, monitor, actor) is None
    service.submit.assert_not_called()


def test_private_steward_owns_even_a_custom_watch_without_a_reserved_target():
    assert managed_watch.watch_source({
        "status": "open", "task_class": "continuous_monitor", "claimed_by": "steward", "watch_only": True,
        "target_key": "custom-signal", "next_due_at": "2024-01-01T00:00:00Z",
    }, "steward") is None
