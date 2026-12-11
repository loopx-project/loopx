from unittest.mock import Mock

from loopx.capabilities.native_chat import managed_goal_continuation as continuation
from loopx.capabilities.native_chat.steward_monitor_turns import advancement_turn_id


def test_idle_employee_advances_independent_admitted_todo_when_selected_retained(monkeypatch):
    actor = {"schema_version": "loopx_managed_session_actor_v0", "goal_id": "example", "agent_id": "worker", "session_id": "original"}
    primary = {"todo_id": "first", "claimed_by": "worker", "task_class": "advancement_task",
               "status": "open", "priority": "P0", "updated_at": "2030-01-01"}
    independent = {**primary, "todo_id": "second", "priority": "P1"}
    default_guard = {"should_run": True, "effective_action": "normal_run", "selected_todo": primary}
    seen_projectors = []
    seen_argvs = []

    def fake_native_command(_controller, argv, **kwargs):
        seen_projectors.append(kwargs.get("operator_inbox_urgency_projector"))
        seen_argvs.append(list(argv))
        assert "--todo-id" not in argv, "dry-run quota guard must never pass --todo-id"
        return default_guard

    monkeypatch.setattr(continuation, "native_command", fake_native_command)
    service, monitor = Mock(), Mock()
    service.controller.registry_path = None
    service.store.load_session.return_value = {"continue_goal": True, "continuation_reply_route": None}
    monitor.todos.return_value = [primary, {**primary, "claimed_by": "peer", "todo_id": "foreign"},
                                 {**primary, "task_class": "continuous_monitor"}, independent]
    recorded = {"managed." + advancement_turn_id(primary)}
    service.store.turn_for_client.side_effect = lambda sid, key: {} if key in recorded else None
    service.submit.return_value = ({"turn_id": "result"}, True)
    # Default guard still selects `first` (already attempted at its current revision),
    # so continuation advances independent `second` once without ever re-submitting `first`
    # or issuing an invalid `--dry-run --todo-id` guard call.
    assert continuation.advance_idle_session(service, monitor, actor) == {"turn_id": "result"}
    assert callable(seen_projectors[0])
    assert len(seen_argvs) == 1
    key = advancement_turn_id(independent)
    service.submit.assert_called_once_with("original", agent_id="worker", operation_id=key,
                                          todo_id="second", _automatic=True)
    # Once `second` also has a retained attempt at its current revision, neither Todo re-runs.
    recorded.add("managed." + key)
    assert continuation.advance_idle_session(service, monitor, actor) is None
    assert service.submit.call_count == 1
    # Non-normal default guard action still blocks advancement.
    default_guard.update(effective_action="unsettled_host_turn_recovery")
    recorded.clear()
    assert continuation.advance_idle_session(service, monitor, actor) is None
    assert service.submit.call_count == 1


def test_idle_employee_skips_blocked_or_dependent_fallback_todos(monkeypatch):
    actor = {"schema_version": "loopx_managed_session_actor_v0", "goal_id": "example", "agent_id": "worker", "session_id": "original"}
    primary = {"todo_id": "first", "claimed_by": "worker", "task_class": "advancement_task",
               "status": "open", "priority": "P0", "updated_at": "2030-01-01"}
    summary_blocked = {**primary, "todo_id": "second", "priority": "P1"}
    dep_blocked = {**primary, "todo_id": "third", "priority": "P1", "depends_on": ["first"]}

    def fake_native_command(_controller, argv, **_kwargs):
        assert "--todo-id" not in argv
        return {
            "should_run": True,
            "effective_action": "normal_run",
            "selected_todo": primary,
            "agent_todo_summary": {
                "resume_blocked_items": [{"todo_id": "second"}],
            },
        }

    monkeypatch.setattr(continuation, "native_command", fake_native_command)
    service, monitor = Mock(), Mock()
    service.controller.registry_path = None
    service.store.load_session.return_value = {"continue_goal": True, "continuation_reply_route": None}
    monitor.todos.return_value = [primary, summary_blocked, dep_blocked]
    recorded = {"managed." + advancement_turn_id(primary)}
    service.store.turn_for_client.side_effect = lambda sid, key: {} if key in recorded else None

    assert continuation.advance_idle_session(service, monitor, actor) is None
    service.submit.assert_not_called()


def test_replan_is_bound_to_its_original_obligation(monkeypatch):
    guard = {"should_run": True, "effective_action": "autonomous_replan_required",
             "replan_action_packet": {"obligation_id": "revision-one"}}
    monkeypatch.setattr(continuation, "native_command", lambda *args, **kwargs: guard)
    service = Mock()
    service.controller.registry_path = None
    service.store.load_session.return_value = {"continue_goal": True, "continuation_reply_route": None}
    service.store.turn_for_client.return_value = None
    service.submit.return_value = ({"turn_id": "governance"}, True)
    actor = {"schema_version": "loopx_managed_session_actor_v0", "goal_id": "example", "agent_id": "employee", "session_id": "original"}
    assert continuation.advance_idle_session(service, Mock(), actor) == {"turn_id": "governance"}
    assert "todo_id" not in service.submit.call_args.kwargs
    service.store.turn_for_client.return_value = {"status": "completed"}
    assert continuation.advance_idle_session(service, Mock(), actor) is None
    assert service.submit.call_count == 1


def test_reply_due_delivers_idle_mention_or_falls_back_when_already_delivered(monkeypatch):
    from loopx.extensions.lark import managed_inbox_steering

    actor = {"schema_version": "loopx_managed_session_actor_v0", "goal_id": "example", "agent_id": "worker", "session_id": "original"}
    todo = {"todo_id": "todo_goal", "claimed_by": "worker", "task_class": "advancement_task",
            "status": "open", "priority": "P0", "updated_at": "2030-01-01"}
    guards = iter([
        {"should_run": True, "effective_action": "lark_inbox_reply_due"},
        {"should_run": True, "effective_action": "lark_inbox_reply_due"},
        {"should_run": True, "effective_action": "normal_run", "selected_todo": todo},
    ])
    monkeypatch.setattr(continuation, "native_command", lambda *args, **kwargs: next(guards))
    deliveries = iter([{"turn_id": "mention-turn", "origin": "lark"}, None])
    monkeypatch.setattr(managed_inbox_steering, "deliver_idle_mention", lambda service, act, route: next(deliveries))

    service, monitor = Mock(), Mock()
    service.controller.registry_path = None
    service.store.load_session.return_value = {"continue_goal": True, "continuation_reply_route": "group_a"}
    service.store.turn_for_client.return_value = None
    monitor.todos.return_value = [todo]
    service.submit.return_value = ({"turn_id": "goal-turn"}, True)

    assert continuation.advance_idle_session(service, monitor, actor) == {"turn_id": "mention-turn", "origin": "lark"}
    service.submit.assert_not_called()

    # When every enrolled-route mention was already delivered once, fall back to Goal work.
    assert continuation.advance_idle_session(service, monitor, actor) == {"turn_id": "goal-turn"}
    service.submit.assert_called_once_with(
        "original",
        agent_id="worker",
        operation_id=advancement_turn_id(todo),
        todo_id="todo_goal",
        _automatic=True,
    )


from tests.test_native_steward_private import steward as steward  # noqa: E402, F401


def test_real_quota_advances_independent_todo_when_selected_todo_retained(
    steward, tmp_path, monkeypatch
):
    """Real quota should-run (unmocked native_command) advances independent Todo #2 without QUOTA_VALIDATION_FAILED."""
    from loopx.capabilities.native_chat.steward_monitor import StewardMonitor
    from tests.test_native_steward_turn_host import cli, managed_fixture

    service, session, actor, todo1_id, _observation, _capture = managed_fixture(
        steward, tmp_path, monkeypatch, provider="sqlite", validator=False
    )
    _store, runtime, *_ = steward
    # Add an independent open Todo #2 (P1), a blocked Todo #3 (P0), and a future-deferred Todo #4 (P0).
    todo2_id = cli(
        runtime,
        "todo",
        "add",
        "--goal-id",
        actor["goal_id"],
        "--role",
        "agent",
        "--claimed-by",
        actor["agent_id"],
        "--priority",
        "P1",
        "--text",
        "Independent follow-up task two.",
        "--execute",
    )["todo_id"]
    todo3_id = cli(
        runtime,
        "todo",
        "add",
        "--goal-id",
        actor["goal_id"],
        "--role",
        "agent",
        "--claimed-by",
        actor["agent_id"],
        "--priority",
        "P0",
        "--status",
        "blocked",
        "--reason",
        "Waiting on external review signoff.",
        "--text",
        "Blocked task three must never be submitted.",
        "--execute",
    )["todo_id"]
    todo4_id = cli(
        runtime,
        "todo",
        "add",
        "--goal-id",
        actor["goal_id"],
        "--role",
        "agent",
        "--claimed-by",
        actor["agent_id"],
        "--priority",
        "P0",
        "--status",
        "deferred",
        "--resume-when",
        "resume_at:2099-01-01T00:00:00+00:00",
        "--reason",
        "Deferred until future schedule window.",
        "--text",
        "Future-deferred task four must never be submitted.",
        "--execute",
    )["todo_id"]
    service.store.update_session(session["session_id"], continue_goal=True)
    employee_actor = {
        **actor,
        "schema_version": "loopx_managed_session_actor_v0",
        "session_id": session["session_id"],
    }
    monitor = StewardMonitor(runtime)
    todos_by_id = {row["todo_id"]: row for row in monitor.todos(employee_actor)}
    assert {todo1_id, todo2_id, todo3_id, todo4_id}.issubset(todos_by_id)
    # Mark any pre-existing open Todos other than todo1_id/todo2_id as done so the test
    # isolates exactly {todo1_id (retained), todo2_id (independent), todo3_id (blocked), todo4_id (deferred)}.
    for tid, row in todos_by_id.items():
        if tid not in {todo1_id, todo2_id, todo3_id, todo4_id} and row.get("status") == "open":
            cli(runtime, "todo", "done", "--goal-id", actor["goal_id"], "--todo-id", tid, "--execute")

    # Record a retained completed wait attempt for Todo #1 at its current updated_at.
    todo1_op = advancement_turn_id(todos_by_id[todo1_id])
    service.store.accept_managed_turn(
        session["session_id"],
        client_turn_id="managed." + todo1_op,
        message="Prior retained attempt on Todo #1.",
        display_message="Prior retained attempt on Todo #1.",
        origin="native_loopx",
        loopx_execution=True,
        loopx_request={"actor": employee_actor, "todo_id": todo1_id},
    )
    prior_turn = service.store.turn_for_client(session["session_id"], "managed." + todo1_op)
    assert prior_turn is not None
    service.store.update_turn(session["session_id"], prior_turn["turn_id"], status="completed")
    service.store.update_session(session["session_id"], active_turn_id=None)

    submitted: list[dict[str, object]] = []

    def recording_submit(session_id, *, agent_id, operation_id, todo_id=None, _automatic=False):
        submitted.append(
            {
                "session_id": session_id,
                "agent_id": agent_id,
                "operation_id": operation_id,
                "todo_id": todo_id,
                "_automatic": _automatic,
            }
        )
        # Record the submitted turn as retained so the next idle tick observes it.
        accepted = service.store.accept_managed_turn(
            session_id,
            client_turn_id="managed." + operation_id,
            message="Recorded automatic submission.",
            display_message="Recorded automatic submission.",
            origin="native_loopx",
            loopx_execution=True,
            loopx_request={"actor": employee_actor, "todo_id": todo_id},
        )
        service.store.update_turn(session_id, accepted.turn["turn_id"], status="completed")
        service.store.update_session(session_id, active_turn_id=None)
        return accepted.turn, accepted.created

    monkeypatch.setattr(service, "submit", recording_submit)

    # Real unmocked `quota should-run --dry-run` selects Todo #1 (retained), skips
    # blocked Todo #3 and future-deferred Todo #4, and submits independent Todo #2 exactly once!
    first_result = continuation.advance_idle_session(service, monitor, employee_actor)
    assert first_result is not None
    assert [row["todo_id"] for row in submitted] == [todo2_id]
    assert submitted[0]["operation_id"] == advancement_turn_id(todos_by_id[todo2_id])

    # Next idle tick: both Todo #1 and Todo #2 have retained attempts and Todo #3/#4 remain
    # blocked/deferred -> returns None with zero extra submits.
    second_result = continuation.advance_idle_session(service, monitor, employee_actor)
    assert second_result is None
    assert len(submitted) == 1


def test_acquire_steward_task_lease_recovers_from_historical_identity_mismatch(monkeypatch):
    import pytest

    from loopx.capabilities.native_chat import steward_commands

    acquire_keys: list[str] = []

    def fake_native_command(_controller, argv, **_kwargs):
        if argv[:2] == ["task-lease", "inspect"]:
            return {
                "ok": True,
                "active": False,
                "lease": {
                    "version": 14,
                    "idempotency_key": "managed-session.other-turn-in-between",
                    "owner": "worker",
                },
            }
        assert argv[:2] == ["task-lease", "acquire"]
        key = argv[argv.index("--idempotency-key") + 1]
        acquire_keys.append(key)
        if key == "managed-session.advancement.abc":
            raise steward_commands.NativeStewardCommandError(
                {
                    "ok": False,
                    "error_code": "coordination_operation_identity_mismatch",
                    "error": "operation id already names a different coordination request",
                }
            )
        return {"ok": True, "lease": {"version": 15, "idempotency_key": key, "owner": "worker"}}

    monkeypatch.setattr(steward_commands, "native_command", fake_native_command)
    request = {
        "actor": {"goal_id": "g1", "agent_id": "worker"},
        "todo_id": "todo_1",
        "turn_instance_id": "managed-session.advancement.abc",
    }
    lease = steward_commands.acquire_steward_task_lease(
        Mock(),
        request,
        "turn-99",
        recovery=False,
        admission_retry=False,
        claim_args=None,
    )
    assert acquire_keys == [
        "managed-session.advancement.abc",
        "managed-session.advancement.abc.admission-retry.turn-99",
    ]
    assert lease["version"] == 15

    active_keys: list[str] = []

    def fake_active_command(_controller, argv, **_kwargs):
        if argv[:2] == ["task-lease", "inspect"]:
            return {"ok": True, "active": True, "lease": {"version": 15, "idempotency_key": "other", "owner": "peer"}}
        active_keys.append(argv[argv.index("--idempotency-key") + 1])
        raise steward_commands.NativeStewardCommandError(
            {"ok": False, "error_code": "coordination_operation_identity_mismatch", "error": "mismatch"}
        )

    monkeypatch.setattr(steward_commands, "native_command", fake_active_command)
    with pytest.raises(steward_commands.NativeStewardCommandError):
        steward_commands.acquire_steward_task_lease(
            Mock(),
            request,
            "turn-100",
            recovery=False,
            admission_retry=False,
            claim_args=None,
        )
    assert active_keys == ["managed-session.advancement.abc"]


def test_idle_employee_chains_bounded_validated_progress_and_halts_on_non_progress(monkeypatch):
    actor = {
        "schema_version": "loopx_managed_session_actor_v0",
        "goal_id": "example",
        "agent_id": "worker",
        "session_id": "original",
    }
    todo = {
        "todo_id": "multi_turn_todo",
        "claimed_by": "worker",
        "task_class": "advancement_task",
        "status": "open",
        "priority": "P0",
        "updated_at": "2030-01-01",
    }
    independent = {**todo, "todo_id": "next_independent_todo", "priority": "P1"}
    guard = {"should_run": True, "effective_action": "normal_run", "selected_todo": todo}
    monkeypatch.setattr(continuation, "native_command", lambda *_a, **_kw: guard)

    def _committed_progress_turn(*, replayed: bool = False):
        if replayed:
            return {
                "status": "completed",
                "response": {
                    "native_loopx": {
                        "status": "committed",
                        "result_kind": "validated_progress",
                        "replayed": True,
                        "dry_run": False,
                        "quota_slot_spend_count": 1,
                        "effects": {"host_invoked": False, "state_written": False, "quota_spent": False},
                        "journal_observation": {
                            "recorded_effects": {"host_invoked": True, "state_written": True, "quota_spent": True}
                        },
                        "receipt": {
                            "status": "committed",
                            "lineage": {"goal_id": "example", "agent_id": "worker", "todo_id": "multi_turn_todo"},
                        },
                    }
                },
            }
        return {
            "status": "completed",
            "response": {
                "native_loopx": {
                    "status": "committed",
                    "result_kind": "validated_progress",
                    "effects": {"state_written": True, "quota_spent": True},
                    "receipt": {
                        "status": "committed",
                        "lineage": {"goal_id": "example", "agent_id": "worker", "todo_id": "multi_turn_todo"},
                    },
                }
            },
        }

    base = advancement_turn_id(todo)
    recorded: dict[str, dict[str, object]] = {"managed." + base: _committed_progress_turn()}
    service, monitor = Mock(), Mock()
    service.controller.registry_path = None
    service.store.load_session.return_value = {"continue_goal": True, "continuation_reply_route": None}
    service.store.turn_for_client.side_effect = lambda _sid, key: recorded.get(key)
    service.submit.return_value = ({"turn_id": "next_turn"}, True)
    monitor.todos.return_value = [todo]

    # Committed quota-charged validated_progress advances deterministically to .progress.1, then .progress.2.
    assert continuation.advance_idle_session(service, monitor, actor) == {"turn_id": "next_turn"}
    service.submit.assert_called_with(
        "original", agent_id="worker", operation_id=f"{base}.progress.1", todo_id="multi_turn_todo", _automatic=True
    )
    # Native replay of an already-settled, quota-charged progress receipt ALSO chains cleanly.
    recorded[f"managed.{base}.progress.1"] = _committed_progress_turn(replayed=True)
    assert continuation.advance_idle_session(service, monitor, actor) == {"turn_id": "next_turn"}
    service.submit.assert_called_with(
        "original", agent_id="worker", operation_id=f"{base}.progress.2", todo_id="multi_turn_todo", _automatic=True
    )

    # Any non-progress, uncharged replay, or lineage-mismatched turn halts the chain immediately.
    for stopper in (
        {"status": "completed", "response": {"native_loopx": {"status": "stopped", "result_kind": "wait", "effects": {"state_written": False, "quota_spent": False}}}},
        {"status": "completed", "response": {"native_loopx": {"status": "failed", "result_kind": "validation_failed", "effects": {"state_written": False, "quota_spent": False}}}},
        {"status": "completed", "response": {"native_loopx": {"status": "committed", "result_kind": "validated_progress", "effects": {"state_written": True, "quota_spent": False}}}},
        {"status": "completed", "response": {"native_loopx": {"status": "committed", "result_kind": "validated_progress", "replayed": True, "dry_run": False, "quota_slot_spend_count": 0, "effects": {"host_invoked": False, "state_written": False, "quota_spent": False}, "journal_observation": {"recorded_effects": {"host_invoked": True, "state_written": True, "quota_spent": False}}}}},
        {"status": "completed", "response": {"native_loopx": {"status": "committed", "result_kind": "validated_progress", "effects": {"state_written": True, "quota_spent": True}, "receipt": {"status": "committed", "lineage": {"goal_id": "example", "agent_id": "worker", "todo_id": "other_todo"}}}}},
        {"status": "running", "response": {}},
    ):
        recorded[f"managed.{base}.progress.2"] = stopper
        assert continuation.advance_idle_session(service, monitor, actor) is None

    # Bounded ceiling stops chaining after MAX_MANAGED_PROGRESS_CONTINUATIONS steps and falls through to independent Todo.
    for step in range(1, continuation.MAX_MANAGED_PROGRESS_CONTINUATIONS + 1):
        recorded[f"managed.{base}.progress.{step}"] = _committed_progress_turn()
    assert continuation.advance_idle_session(service, monitor, actor) is None
    monitor.todos.return_value = [todo, independent]
    assert continuation.advance_idle_session(service, monitor, actor) == {"turn_id": "next_turn"}
    service.submit.assert_called_with(
        "original",
        agent_id="worker",
        operation_id=advancement_turn_id(independent),
        todo_id="next_independent_todo",
        _automatic=True,
    )
