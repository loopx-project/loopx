from __future__ import annotations

from unittest.mock import Mock

from loopx.capabilities.native_chat import managed_goal_continuation as continuation
from loopx.capabilities.native_chat.managed_goal_continuation import (
    advancement_turn_id,
    continuation_status,
)


def _base_actor() -> dict[str, str]:
    return {
        "schema_version": "loopx_managed_session_actor_v0",
        "goal_id": "example",
        "agent_id": "worker",
        "session_id": "original",
    }


def _make_service(session_row: dict[str, object]) -> Mock:
    service = Mock()
    service.controller = Mock()
    service.controller.registry_path = None
    service.controller._managed_continuation_checks = {}
    service.store.load_session.return_value = session_row
    service.store.list_turns.return_value = []
    service.store.turn_for_client.return_value = None
    return service


def test_disqualified_advancement_records_admission_failed_instead_of_eligible_no_new_work(monkeypatch) -> None:
    actor = _base_actor()
    todo = {
        "todo_id": "todo-1",
        "claimed_by": "worker",
        "task_class": "advancement_task",
        "status": "open",
        "priority": "P1",
        "updated_at": "2030-01-01T00:00:00Z",
    }
    guard = {
        "should_run": True,
        "effective_action": "normal_run",
        "selected_todo": todo,
        "goal_boundary": {},
    }
    session_row = {
        "session_id": "original",
        "continue_goal": True,
        "continuation_reply_route": None,
    }
    service = _make_service(session_row)
    monkeypatch.setattr(continuation, "native_command", lambda *_a, **_kw: guard)
    monkeypatch.setattr(continuation, "native_agent_todos", lambda *_: [todo])
    monkeypatch.setattr(continuation, "_submit_idle_replan", lambda *_a, **_kw: None)

    monkeypatch.setattr(
        continuation,
        "_resolve_managed_advancement_operation_id",
        lambda *_a, **_kw: None,
    )

    assert continuation.advance_idle_session(service, actor) is None
    assert continuation_status(service.controller, session_row)["state"] == "admission_failed"


def test_multi_choice_disqualified_advancement_records_admission_failed(monkeypatch) -> None:
    actor = _base_actor()
    first = {
        "todo_id": "todo-1",
        "claimed_by": "worker",
        "task_class": "advancement_task",
        "status": "open",
        "priority": "P1",
        "updated_at": "2030-01-01T00:00:00Z",
    }
    second = {**first, "todo_id": "todo-2"}
    guard = {
        "should_run": True,
        "effective_action": "normal_run",
        "selected_todo": first,
        "action_portfolio": {
            "selection_policy": {"requires_explicit_turn_binding": True},
            "suggested_actions": [{"todo_id": "todo-1"}, {"todo_id": "todo-2"}],
        },
        "goal_boundary": {},
    }
    session_row = {
        "session_id": "original",
        "continue_goal": True,
        "continuation_reply_route": None,
    }
    service = _make_service(session_row)
    monkeypatch.setattr(continuation, "native_command", lambda *_a, **_kw: guard)
    monkeypatch.setattr(continuation, "native_agent_todos", lambda *_: [first, second])
    monkeypatch.setattr(continuation, "_submit_idle_replan", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        continuation,
        "_resolve_managed_advancement_operation_id",
        lambda _store, _actor, row, **_kw: advancement_turn_id(row),
    )
    monkeypatch.setattr(continuation, "_next_advancement", lambda *_a, **_kw: None)

    assert continuation.advance_idle_session(service, actor) is None
    assert continuation_status(service.controller, session_row)["state"] == "admission_failed"


def test_retained_wait_and_empty_candidates_preserve_expected_continuation_states(monkeypatch) -> None:
    actor = _base_actor()
    todo = {
        "todo_id": "todo-1",
        "claimed_by": "worker",
        "task_class": "advancement_task",
        "status": "open",
        "priority": "P1",
        "updated_at": "2030-01-01T00:00:00Z",
    }
    guard = {
        "should_run": True,
        "effective_action": "normal_run",
        "selected_todo": todo,
        "goal_boundary": {},
    }
    session_row = {
        "session_id": "original",
        "continue_goal": True,
        "continuation_reply_route": None,
    }

    service_wait = _make_service(session_row)
    monkeypatch.setattr(continuation, "native_command", lambda *_a, **_kw: guard)
    monkeypatch.setattr(continuation, "native_agent_todos", lambda *_: [todo])
    monkeypatch.setattr(continuation, "_submit_idle_replan", lambda *_a, **_kw: None)

    def fake_resolve_wait(*_args, **kwargs):
        kwargs["on_wait"](False)
        return None

    monkeypatch.setattr(continuation, "_resolve_managed_advancement_operation_id", fake_resolve_wait)
    assert continuation.advance_idle_session(service_wait, actor) is None
    assert continuation_status(service_wait.controller, session_row)["state"] == "retained_wait"

    report_only = {**todo, "todo_id": "todo-report", "action_kind": "generate_periodic_report"}
    service_empty = _make_service(session_row)
    monkeypatch.setattr(continuation, "native_agent_todos", lambda *_: [report_only])
    assert continuation.advance_idle_session(service_empty, actor) is None
    assert continuation_status(service_empty.controller, session_row)["state"] == "eligible"
