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
@pytest.mark.parametrize("failure", ["", "lock", "lock_then_auth", "auth", "host", "lock_then_host", "host_default"])
def test_watch_uses_one_read_only_turn_and_preserves_the_owner_interval(
    steward, tmp_path, monkeypatch, provider, failure,  # noqa: F811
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
    if failure != "host_default":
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
    expected_suffix = ""
    pending_guard = continuation.check_continuation(service, actor, (), session=session)[1]
    host_failed = failure in ("host", "lock_then_host", "host_default")
    if host_failed:
        from loopx.capabilities.native_chat import steward_turn_execution

        def lose_response(*args, **kwargs):
            raise RuntimeError("The observation channel lost the final response.")

        monkeypatch.setattr(steward_turn_execution, "_finalize_candidate_and_build_result", lose_response)
    if failure:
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

    if failure in ("lock", "lock_then_auth", "lock_then_host"):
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
        expected_suffix = ".precommit-retry"
    if failure in ("auth", "lock_then_auth"):
        from loopx.hosts.errors import CodexChatAgentError

        with monkeypatch.context() as patch:
            patch.setattr(runtime, "_ensure_adapter_locked", Mock(side_effect=CodexChatAgentError(
                "Account owner starting", error_code="model_auth_unavailable", gate=None)))
            assert not pump_steward_monitors(runtime)
            status = continuation.continuation_status(runtime, store.load_session(sid))
            assert status["state"] == "waiting" and status["reason"] == "model_auth_unavailable"
        from loopx.capabilities.native_chat.steward_monitor_turns import monitor_turn_id
        key = "managed." + monitor_turn_id(source) + expected_suffix
        refused = store.turn_for_client(sid, key)
        assert refused["status"] == "failed" and refused["started_at"] is None
        clear_steward_monitor_check_hints(runtime, sid)
        monkeypatch.setattr(managed_retry, "timestamp_age_at_least", lambda *a, **kw: True)
        expected_suffix += ".admission-retry"
    earliest = datetime.now(timezone.utc) + timedelta(hours=12)
    turns = pump_steward_monitors(runtime)
    assert len(turns) == 1
    result = finish(runtime, turns[0])
    assert result["status"] == "completed", result
    if failure:
        assert result["client_turn_id"].endswith(expected_suffix)
    if failure in ("auth", "lock_then_auth"):
        assert store.load_turn(sid, refused["turn_id"]) == refused
    if failure in ("lock", "lock_then_auth", "lock_then_host"):
        assert store.load_turn(sid, failed["turn_id"]) == failed
    native = result["response"]["native_loopx"]
    assert result["session_id"] == sid, result["loopx_request"]
    assert "result_kind" in native, (native.keys(), native.get("status"), native.get("reason"), result["response"].get("message"))
    assert native["result_kind"] == ("host_failure" if host_failed else "wait")
    assert native["effects"]["state_written"] is False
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
        service = ManagedSessionTurn(restarted)
        operation, due = managed_watch.observation_window(service, actor, source, pending_guard)
        assert operation is None and due >= earliest
        assert capture.read_bytes() == after
        # A nonterminal, failed, foreign or effectful observation cannot authorize another model call.
        from loopx.capabilities.native_chat.steward_monitor_turns import monitor_turn_id
        from loopx.control_plane.turn_driver.loop_controller import scheduled_turn_followups

        expected_operation = monitor_turn_id(source)
        for replacement in (
            {"status": "running"}, {"status": "failed"}, {"loopx_request": {}}, {"_automatic_continuation": False},
            {"response": {"native_loopx": {**native, "replayed": True}}},
            {"response": {"native_loopx": {**native, "scheduler": {"completed": True}}}},
            {"response": {"native_loopx": {**native, "settlement_result": 1}}},
            {"response": {"native_loopx": {**native, "agent_selection": 1}}},
            {"response": {"native_loopx": {**native, "effects": {**native["effects"], "quota_spent": True}}}},
        ):
            changed = managed_watch._observation(service, actor, source, expected_operation, {**result, **replacement})
            assert changed is None or not any(scheduled_turn_followups(pending_guard, [changed], actor=actor))
        legacy = {k: v for k, v in result.items() if k != "_automatic_continuation"}
        historical = managed_watch._observation(service, actor, source, expected_operation, legacy)
        assert (historical is None) == host_failed
        if host_failed:
            proof = managed_watch._observation(service, actor, source, expected_operation, result)
            facts = proof.watch_observation
            journal = facts["journal"]
            invalid = [None, *({**journal, **delta} for delta in (
                {"admission": None}, {"attempt": 0}, {"has_attempted_effect": True}, {"has_result": True},
                {"request_instance": "unrelated"}, {"selected": {**journal["selected"], "claimed_by": "other"}},
                {"inspection": {**journal["inspection"], "journal_consistent": False}},
                {"inspection": {**journal["inspection"], "owner_matches": False}},
            ))]
            cadence = journal["cadence"]
            if failure == "host_default":
                assert cadence["eligibility"]["state"] == "unconfigured" and "admission" not in journal
            else:
                assert journal["admission"]["reserved"] and cadence["min_interval_minutes"] == 720
            checks = [proof._replace(watch_observation={**facts, "journal": value}) for value in invalid]
            checks.append(proof._replace(watch_observation={**facts, "source": {**source, "target_key": "other"}}))
            unreserved = {k: v for k, v in journal.items() if k != "admission"}
            no_start = {k: v for k, v in proof.execution.items() if k != "admission"}
            invalid_policy = (None, {**cadence, "agent_id": "other"}, {**cadence, "min_interval_minutes": 720})
            for policy in invalid_policy:
                checks.append(proof._replace(
                    execution=no_start, watch_observation={**facts, "journal": {**unreserved, "cadence": policy}},
                ))
            for reservation in (None, {}, {**journal.get("admission", {}), "admitted": True, "reserved": False}):
                checks.append(proof._replace(
                    execution={**proof.execution, "admission": reservation},
                    watch_observation={**facts, "journal": {**journal, "admission": reservation}},
                ))
            for kind in ("auth_failed", "contract_rejected", "quota_exhausted", "session_missing"):
                refused_failure = {**journal["host_failure"], "kind": kind, "retryable": False}
                checks.append(proof._replace(
                    execution={**proof.execution, "host_failure": refused_failure},
                    watch_observation={**facts, "journal": {**journal, "host_failure": refused_failure}},
                ))
            decisions = scheduled_turn_followups(pending_guard, [proof, *checks], actor=actor)
            assert decisions == [{"next_window": True}, *({} for _ in checks)]
        monkeypatch.setattr(managed_watch, "now_utc", lambda: due - timedelta(milliseconds=1))
        assert managed_watch.observation_window(service, actor, source, pending_guard) == (None, due)
        monkeypatch.setattr(managed_watch, "now_utc", lambda: due)
        second, _ = managed_watch.observation_window(service, actor, source, pending_guard)
        assert second and "managed." + second != result["client_turn_id"]
        monkeypatch.setattr(managed_watch, "now_utc", lambda: due + timedelta(hours=72))
        assert managed_watch.observation_window(service, actor, source, pending_guard) == (second, None)
        assert restarted.store.load_turn(sid, result["turn_id"]) == result
        assert capture.read_bytes() == after


@pytest.mark.parametrize("change", [
    {"status": "done"}, {"watch_only": False}, {"claimed_by": "peer"}, {"resume_ready": False},
    {"next_due_at": "2099-01-01T00:00:00Z"}, {"next_due_at": "2024-02-01T00:00:00Z"},
    {"target_key": "other"}, {"target_key": "managed-session-watch.original"},
    {"target_key": "steward-portfolio-watch"}, {"target_key": "cadence_example"},
    {"action_kind": "local_runtime_observe"}, {"action_kind": "generate_periodic_report"},
])
def test_stale_foreign_or_dedicated_watch_does_not_start_a_managed_model_turn(monkeypatch, change):
    service = Mock()
    service.store.load_session.return_value = {}
    service.store.turn_for_client.return_value = None
    actor = {"session_id": "original", "goal_id": "goal", "agent_id": "worker"}
    selected = {"todo_id": "todo_watch", "claimed_by": "worker", "task_class": "continuous_monitor",
                "target_key": "example", "status": "open", "next_due_at": "2024-01-01T00:00:00Z"}
    monkeypatch.setattr(continuation, "native_agent_todos", lambda *_: [{**selected, "cadence": "12h", "watch_only": True, **change}])
    guard = {"should_run": True, "effective_action": "normal_run", "selected_todo": selected,
             "automation_cadence_readback": {"eligibility": {"state": "eligible", "eligible_now": True}}}
    monkeypatch.setattr(continuation, "_should_run_guard", lambda *a, **kw: guard)
    assert continuation.advance_idle_session(service, actor) is None
    service.submit.assert_not_called()


def test_private_steward_owns_even_a_custom_watch_without_a_reserved_target():
    assert managed_watch.watch_source({
        "status": "open", "task_class": "continuous_monitor", "claimed_by": "steward", "watch_only": True,
        "target_key": "custom-signal", "next_due_at": "2024-01-01T00:00:00Z",
    }, "steward") is None


def test_watch_source_accepts_standard_monitor_action_kind_and_rejects_write_kinds():
    base = {
        "todo_id": "todo_monitor_std",
        "status": "open",
        "task_class": "continuous_monitor",
        "claimed_by": "worker-monitor",
        "watch_only": True,
        "target_key": "periodic-alert-watch",
        "cadence": "30m",
        "next_due_at": "2024-01-01T00:00:00Z",
    }
    accepted = managed_watch.watch_source({**base, "action_kind": "monitor"}, "worker-monitor")
    assert accepted == {
        "todo_id": "todo_monitor_std",
        "target_key": "periodic-alert-watch",
        "next_due_at": "2024-01-01T00:00:00Z",
        "cadence": "30m",
        "action_kind": "monitor",
    }
    assert managed_watch.watch_source({**base, "action_kind": "implement"}, "worker-monitor") is None


def test_ark_managed_agent_registered_watch_admits_readonly_sandbox_and_next_window(
    steward, tmp_path, monkeypatch,  # noqa: F811
):
    """An Ark Managed Agent session with a due monitor Todo gets remote_managed_sandbox read_only_advisory policy."""
    from loopx.control_plane.effect_runtime import effect_runtime_result
    from loopx.control_plane.turn_driver.loop_controller import ScheduledTurnCheck, scheduled_turn_followups

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    _, runtime, _, _, binding, _, _ = steward
    initial, managed = original(steward)
    storage(runtime, "sqlite")
    plan = managed.prepare(binding["binding_id"], session_id=initial)["plan"]
    employee = managed.prepare(
        binding["binding_id"], session_id=initial, expected_plan_id=plan["plan_id"], execute=True
    )["actor"]
    goal, agent = employee["goal_id"], "ark-monitor-agent"
    registry = json.loads(runtime.registry_path.read_text())
    current = next(g for g in registry["goals"] if g["id"] == goal)
    current["coordination"]["registered_agents"].append(agent)
    runtime.registry_path.write_text(json.dumps(registry))
    workspace = Path(load_goal_from_registry(runtime.registry_path, goal)["repo"]).resolve()
    watch_due = (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat()
    item = cli(
        runtime, "todo", "add", "--goal-id", goal, "--role", "agent",
        "--text", "Run periodic read-only alert watch.", "--claimed-by", agent,
        "--task-class", "continuous_monitor", "--action-kind", "monitor",
        "--target-key", "ark-ma-periodic-watch", "--watch-only", "--cadence", "30m",
        "--next-due-at", watch_due, "--execute",
    )
    sid = "a" * 32
    session_state = {
        "session_id": sid,
        "goal_id": goal,
        "goal_instance_id": None,
        "managed_agent_id": agent,
        "managed_workspace_path": str(workspace),
        "agent_id": "ark-managed-agent",
        "executor_endpoint_id": "ark-managed-agent",
        "adapter_kind": "ark_managed_agent",
        "session_mode": "managed_runtime",
        "channel_id": f"agent.{agent}",
        "status": "ready",
        "active_turn_id": None,
        "continue_goal": True,
    }
    actor = {
        "schema_version": "loopx_managed_session_actor_v0",
        "session_id": sid,
        "goal_id": goal,
        "goal_instance_id": None,
        "agent_id": agent,
        "workspace_path": str(workspace),
    }
    source = {
        "todo_id": item["todo_id"],
        "target_key": "ark-ma-periodic-watch",
        "next_due_at": watch_due,
        "cadence": "30m",
        "action_kind": "monitor",
    }
    req = {
        "operation": "native_turn",
        "host": "ark-managed-agent",
        "actor": actor,
        "turn_instance_id": "monitor.watch-ark-1",
        "todo_id": item["todo_id"],
        "validation_command": None,
        "work_kind": "native_turn",
        "registered_watch": source,
    }
    admitted = effect_runtime_result(
        "collaboration.session.managed_turn.admit",
        {
            "session": session_state,
            "queued_turn_count": 0,
            "goal_active": True,
            "goal": {
                "goal_id": goal,
                "goal_instance_id": None,
                "status": "active",
                "workspace_path": str(workspace),
                "registered_agents": [agent],
            },
            "request": req,
            "registered_watch": source,
        },
    )
    assert admitted["goal_workspace_path"] == str(workspace)
    policy = effect_runtime_result(
        "collaboration.session.managed_turn.sandbox_policy",
        {
            "host": "ark-managed-agent",
            "actor": actor,
            "authority": {
                "should_run": True,
                "normal_delivery_allowed": True,
                "_work_identity": {"goal_id": goal, "agent_id": agent, "todo_id": item["todo_id"]},
                "execution_preparation": {
                    "todo_id": item["todo_id"],
                    "agent_id": agent,
                    "state": "ready",
                    "delivery_allowed": True,
                },
                "heartbeat_receipt": {"settlement_identity": {"todo_id": item["todo_id"]}},
                "selected_todo": {"todo_id": item["todo_id"]},
                "work_boundary": {"write_scope": ["**"]},
            },
            "validation": {
                "todo_id": item["todo_id"],
                "state": "ready",
            },
            "registered_watch": source,
        },
    )
    assert policy == {
        "type": "remote_managed_sandbox",
        "sandboxEnforced": True,
        "readOnlyEnforced": False,
        "workspacePath": str(workspace),
        "admittedWriteScope": "read_only_advisory",
    }
    guard = continuation.check_continuation(ManagedSessionTurn(runtime), actor, (), session=session_state)[1]
    assert guard["effective_action"] == "normal_run"
    assert guard["selected_todo"]["todo_id"] == item["todo_id"]
    turn_key = "sha256:" + ("1" * 64)
    execution = {
        "schema_version": "loopx_turn_execution_v0",
        "ok": True,
        "dry_run": False,
        "replayed": False,
        "execution_mode": "isolated-headless",
        "mode": "run_once",
        "result_kind": "wait",
        "status": "stopped",
        "host": {"kind": "ark-managed-agent"},
        "scheduler": {"completed": False},
        "quota_slot_spend_count": 0,
        "effects": {
            "host_invoked": True,
            "state_written": False,
            "quota_spent": False,
            "scheduler_acknowledged": False,
        },
        "receipt": {
            "schema_version": "loopx_turn_receipt_validation_v0",
            "ok": True,
            "result_kind": "wait",
            "status": "stopped",
            "turn_key": turn_key,
            "lineage": {"goal_id": goal, "agent_id": agent, "todo_id": item["todo_id"]},
            "commit_eligibility": {"writeback": False, "quota_spend": False, "scheduler_ack": False},
        },
    }
    decisions = scheduled_turn_followups(
        guard,
        [ScheduledTurnCheck(execution, watch_observation={"source": source, "host": "ark-managed-agent"})],
        actor=actor,
    )
    assert decisions == [{"next_window": True}]


@pytest.mark.parametrize("host_kind", ["oar", "ark-managed-agent"])
def test_regular_non_watch_wait_with_empty_write_scope_does_not_report_task_read_only(
    steward, tmp_path, monkeypatch, host_kind,  # noqa: F811
):
    """Regular Pi (OAR) and Ark MA tasks with write_scope=[] returning wait must not set task_read_only."""
    from loopx.chat.ark_ma_chat_adapter import ArkMaChatAdapter
    from loopx.chat.oar_chat_adapter import OarChatAdapter

    isolate_sqlite_runtime(tmp_path, monkeypatch)
    store, runtime, _, _, binding, _, _ = steward
    initial, managed = original(steward)
    storage(runtime, "sqlite")
    plan = managed.prepare(binding["binding_id"], session_id=initial)["plan"]
    employee = managed.prepare(
        binding["binding_id"], session_id=initial, expected_plan_id=plan["plan_id"], execute=True
    )["actor"]
    goal, agent = employee["goal_id"], f"nonwatch-{host_kind}"
    registry = json.loads(runtime.registry_path.read_text())
    current = next(g for g in registry["goals"] if g["id"] == goal)
    current["coordination"]["registered_agents"].append(agent)
    current["coordination"]["write_scope"] = []
    runtime.registry_path.write_text(json.dumps(registry))
    workspace = Path(load_goal_from_registry(runtime.registry_path, goal)["repo"]).resolve()
    cli(
        runtime, "todo", "add", "--goal-id", goal, "--role", "agent",
        "--text", "Validate release readiness without modifying files.", "--claimed-by", agent,
        "--task-class", "advancement_task", "--action-kind", "validate", "--execute",
    )
    wait_answer = json.dumps({
        "result_kind": "wait",
        "classification": "validate_wait",
        "summary": "Waiting for external confirmation.",
        "next_action": "Recheck after confirmation.",
    })
    if host_kind == "oar":
        session = store.create_session(
            goal_id=goal, managed_agent_id=agent, managed_workspace_path=str(workspace),
            agent_id="pi", executor_endpoint_id="pi", adapter_kind="oar_runtime",
            upstream_thread_id="oar-thread-wait-1", channel_id=f"agent.{agent}",
        )
        adapter = object.__new__(OarChatAdapter)
        adapter.runtime_id = "pi"
        adapter.display_name = "Pi"
        adapter.permission_mode = "unrestricted_explicit"
        adapter.session_id = "oar-thread-wait-1"
        adapter.context_generation = "epoch-1"
        adapter.work_dir = workspace
        adapter.healthcheck = lambda: True
        adapter.ensure_started = lambda: None
        adapter.start_native_task_turn = lambda *a, **kw: {"message": wait_answer}
        adapter.set_launch_guard = lambda *a, **kw: None
        adapter.close_session = lambda: None
        adapter.detach_for_shutdown = lambda: None
        adapter.close = lambda: None
    else:
        session = store.create_session(
            goal_id=goal, managed_agent_id=agent, managed_workspace_path=str(workspace),
            agent_id="ark-managed-agent", executor_endpoint_id="ark-managed-agent",
            adapter_kind="ark_managed_agent", upstream_thread_id="sesn-ark-wait-1",
            channel_id=f"agent.{agent}",
        )
        adapter = object.__new__(ArkMaChatAdapter)
        adapter.ark_agent_id = "ark-agent-wait-1"
        adapter.session_id = "sesn-ark-wait-1"
        adapter.context_generation = "epoch-1"
        adapter.work_dir = workspace
        adapter.healthcheck = lambda: True
        adapter.ensure_started = lambda: None
        adapter.start_native_task_turn = lambda *a, **kw: {"message": wait_answer}
        adapter.set_launch_guard = lambda *a, **kw: None
        adapter.close_session = lambda: None
        adapter.detach_for_shutdown = lambda: None
        adapter.close = lambda: None

    sid = session["session_id"]
    runtime.adapters[sid] = adapter
    service = ManagedSessionTurn(runtime)
    service.configure_continuation(sid, agent_id=agent, continue_goal=True)
    turns = pump_steward_monitors(runtime)
    assert len(turns) == 1
    done = finish(runtime, turns[0])
    nl = done["response"]["native_loopx"]
    assert nl["status"] == "stopped"
    assert nl["result_kind"] == "wait"
    assert "task_read_only" not in nl
    status = continuation.continuation_status(runtime, store.load_session(sid))
    assert status.get("task_read_only") is not True
