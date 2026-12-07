from unittest.mock import Mock

from loopx.capabilities.native_chat import managed_goal_continuation as continuation
from loopx.capabilities.native_chat.steward_monitor_turns import advancement_turn_id


def test_idle_employee_skips_a_retained_attempt_and_preserves_other_owners(monkeypatch):
    actor = {"schema_version": "loopx_managed_session_actor_v0", "goal_id": "example", "agent_id": "worker", "session_id": "original"}
    primary = {"todo_id": "first", "claimed_by": "worker", "task_class": "advancement_task",
               "status": "open", "priority": "P0", "updated_at": "2030-01-01"}
    independent = {**primary, "todo_id": "second", "priority": "P1"}
    guard = {"should_run": True, "effective_action": "normal_run", "selected_todo": primary}
    monkeypatch.setattr(continuation, "native_command", lambda *args: guard)
    service, monitor = Mock(), Mock()
    monitor.todos.return_value = [primary, {**primary, "claimed_by": "peer", "todo_id": "foreign"},
                                 {**primary, "task_class": "continuous_monitor"}, independent]
    recorded = {"managed." + advancement_turn_id(primary)}
    service.store.turn_for_client.side_effect = lambda sid, key: {} if key in recorded else None
    service.submit.return_value = ({"turn_id": "result"}, True)
    assert continuation.advance_idle_session(service, monitor, actor) == {"turn_id": "result"}
    key = advancement_turn_id(independent)
    service.submit.assert_called_once_with("original", agent_id="worker", operation_id=key,
                                          todo_id="second", _automatic=True)
    recorded.add("managed." + key)
    assert continuation.advance_idle_session(service, monitor, actor) is None
    guard.update(effective_action="unsettled_host_turn_recovery")
    recorded.clear()
    assert continuation.advance_idle_session(service, monitor, actor) is None
    assert service.submit.call_count == 1


def test_replan_is_bound_to_its_original_obligation(monkeypatch):
    guard = {"should_run": True, "effective_action": "autonomous_replan_required",
             "replan_action_packet": {"obligation_id": "revision-one"}}
    monkeypatch.setattr(continuation, "native_command", lambda *args: guard)
    service = Mock()
    service.store.turn_for_client.return_value = None
    service.submit.return_value = ({"turn_id": "governance"}, True)
    actor = {"schema_version": "loopx_managed_session_actor_v0", "goal_id": "example", "agent_id": "employee", "session_id": "original"}
    assert continuation.advance_idle_session(service, Mock(), actor) == {"turn_id": "governance"}
    assert "todo_id" not in service.submit.call_args.kwargs
    service.store.turn_for_client.return_value = {"status": "completed"}
    assert continuation.advance_idle_session(service, Mock(), actor) is None
    assert service.submit.call_count == 1
