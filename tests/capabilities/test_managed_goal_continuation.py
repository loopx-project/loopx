from unittest.mock import Mock

from loopx.capabilities.native_chat import managed_goal_continuation as continuation
from loopx.capabilities.native_chat.steward_monitor_turns import advancement_turn_id


def test_idle_employee_advances_independent_admitted_todo_when_selected_retained(monkeypatch):
    actor = {"schema_version": "loopx_managed_session_actor_v0", "goal_id": "example", "agent_id": "worker", "session_id": "original"}
    primary = {"todo_id": "first", "claimed_by": "worker", "task_class": "advancement_task",
               "status": "open", "priority": "P0", "updated_at": "2030-01-01"}
    independent = {**primary, "todo_id": "second", "priority": "P1"}
    by_id = {"first": primary, "second": independent}
    default_guard = {"should_run": True, "effective_action": "normal_run", "selected_todo": primary}
    seen_projectors = []
    seen_argvs = []

    def fake_native_command(_controller, argv, **kwargs):
        seen_projectors.append(kwargs.get("operator_inbox_urgency_projector"))
        seen_argvs.append(list(argv))
        if "--todo-id" in argv:
            tid = argv[argv.index("--todo-id") + 1]
            return {"should_run": True, "effective_action": "normal_run", "selected_todo": by_id[tid]}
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
    # so continuation verifies and advances independent `second` via `--todo-id second`
    # without ever re-submitting `first`.
    assert continuation.advance_idle_session(service, monitor, actor) == {"turn_id": "result"}
    assert callable(seen_projectors[0])
    assert any("--todo-id" in argv and "second" in argv for argv in seen_argvs)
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


def test_idle_employee_backs_off_when_fallback_todo_is_refused_by_quota(monkeypatch):
    actor = {"schema_version": "loopx_managed_session_actor_v0", "goal_id": "example", "agent_id": "worker", "session_id": "original"}
    primary = {"todo_id": "first", "claimed_by": "worker", "task_class": "advancement_task",
               "status": "open", "priority": "P0", "updated_at": "2030-01-01"}
    blocked = {**primary, "todo_id": "second", "priority": "P1"}

    def fake_native_command(_controller, argv, **_kwargs):
        if "--todo-id" in argv:
            return {"should_run": False, "effective_action": "blocked", "selected_todo": blocked}
        return {"should_run": True, "effective_action": "normal_run", "selected_todo": primary}

    monkeypatch.setattr(continuation, "native_command", fake_native_command)
    service, monitor = Mock(), Mock()
    service.controller.registry_path = None
    service.store.load_session.return_value = {"continue_goal": True, "continuation_reply_route": None}
    monitor.todos.return_value = [primary, blocked]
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
