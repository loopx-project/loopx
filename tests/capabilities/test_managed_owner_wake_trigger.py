from __future__ import annotations

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from loopx.capabilities.native_chat.queue_api import ChatQueueRequestMixin
from loopx.capabilities.native_chat.steward_managed_mode import ManagedSessionTurn
from loopx.managed_runtime.scheduler import _process_managed_session


class _FakeStore:
    def __init__(self, session: dict[str, object]) -> None:
        self.session = dict(session)
        self.updates: list[dict[str, object]] = []

    def load_session(self, session_id: str) -> dict[str, object] | None:
        return dict(self.session) if session_id == self.session["session_id"] else None

    def queued_turns(self, _session_id: str) -> list[dict[str, object]]:
        return []

    def turn_for_client(self, _session_id: str, _client_id: str) -> None:
        return None

    def update_session(self, session_id: str, **kwargs: object) -> dict[str, object]:
        assert session_id == self.session["session_id"]
        self.updates.append(dict(kwargs))
        for key in ("continue_goal", "continuation_reply_route", "continuation_reply_routes"):
            if key in kwargs:
                self.session[key] = kwargs[key]
        return dict(self.session)


class _FakeController:
    def __init__(self, session: dict[str, object]) -> None:
        self.store = _FakeStore(session)
        self.notified = 0
        self._steward_monitor_next_check: dict[str, float] = {
            f"session.{session['session_id']}": 999999999.0,
            f"stagger.{session['session_id']}": 999999999.0,
        }
        self._steward_monitor_idle_streak: dict[str, int] = {
            str(session["session_id"]): 4,
        }
        self._steward_monitor_failure_state: dict[str, tuple[int, str]] = {}
        self._steward_monitor_failure_witnesses: dict[str, object] = {}

    def _session_adapter_lock(self, _session_id: str):
        return nullcontext()

    def _steward_monitor_pump_notify(self) -> None:
        self.notified += 1


class _FakeQueueHandler(ChatQueueRequestMixin):
    def __init__(self, controller: _FakeController, body: dict[str, object]) -> None:
        self.server = SimpleNamespace(runtime_controller=controller, chat_store=controller.store)
        self._body = body
        self.responses: list[tuple[int, dict[str, object]]] = []
        self.errors: list[tuple[int, str, str | None]] = []

    def _read_json(self, **_kwargs: object) -> dict[str, object]:
        return dict(self._body)

    def _send_json(self, payload: dict[str, object], *, status: int = 200) -> None:
        self.responses.append((status, dict(payload)))

    def _send_error(self, message: str, *, status: int = 400, error_code: str | None = None) -> None:
        self.errors.append((status, message, error_code))


def _sample_session(*, continue_goal: bool = True) -> dict[str, object]:
    return {
        "session_id": "sess-owner-wake-1",
        "goal_id": "demo-goal",
        "managed_agent_id": "worker-a",
        "continue_goal": continue_goal,
        "status": "ready",
        "active_turn_id": None,
        "updated_at": "2026-12-26T00:00:00Z",
    }


def test_http_owner_wake_trigger_clears_backoff_and_schedules_one_shot_wake() -> None:
    session = _sample_session(continue_goal=True)
    controller = _FakeController(session)
    handler = _FakeQueueHandler(
        controller,
        {"agent_id": "worker-a", "owner_wake": True},
    )

    with (
        patch.object(ManagedSessionTurn, "admit", return_value={"ok": True}),
        patch.object(ManagedSessionTurn, "_request", return_value={"actor": {"session_id": session["session_id"], "agent_id": "worker-a"}}),
        patch("loopx.capabilities.native_chat.managed_goal_continuation.continuation_status", return_value={"state": "checking"}),
    ):
        handler._managed_native_turn(str(session["session_id"]), execute=True)

    assert not handler.errors
    assert len(handler.responses) == 1
    status, payload = handler.responses[0]
    assert status == 200
    assert payload["ok"] is True
    assert payload["owner_wake"] is True
    assert payload["continue_goal"] is True
    assert controller.notified == 1
    assert f"session.{session['session_id']}" not in controller._steward_monitor_next_check
    assert str(session["session_id"]) not in controller._steward_monitor_idle_streak
    assert controller._managed_owner_wake_sessions.get(str(session["session_id"])) is True


def test_http_owner_wake_rejects_false_or_paused_continuation() -> None:
    session = _sample_session(continue_goal=False)
    controller = _FakeController(session)

    bad_bool = _FakeQueueHandler(controller, {"agent_id": "worker-a", "owner_wake": False})
    bad_bool._managed_native_turn(str(session["session_id"]), execute=True)
    assert bad_bool.errors and bad_bool.errors[0][0] == 409
    assert "owner_wake must be true" in bad_bool.errors[0][1]

    paused = _FakeQueueHandler(controller, {"agent_id": "worker-a", "owner_wake": True})
    paused._managed_native_turn(str(session["session_id"]), execute=True)
    assert paused.errors and paused.errors[0][0] == 409
    assert "enabled managed continuation" in paused.errors[0][1]


def test_configure_continuation_recheck_sets_owner_wake_and_rejects_paused_owner_wake() -> None:
    session = _sample_session(continue_goal=True)
    controller = _FakeController(session)
    service = ManagedSessionTurn(controller)

    with patch.object(ManagedSessionTurn, "admit", return_value={"ok": True}):
        out = service.configure_continuation(
            str(session["session_id"]),
            agent_id="worker-a",
            continue_goal=True,
        )
    assert out["ok"] is True
    assert out["owner_wake"] is True
    assert controller._managed_owner_wake_sessions.get(str(session["session_id"])) is True

    with pytest.raises(ValueError, match="owner_wake requires continue_goal=true"):
        service.configure_continuation(
            str(session["session_id"]),
            agent_id="worker-a",
            continue_goal=False,
            owner_wake=True,
        )

    paused_out = service.configure_continuation(
        str(session["session_id"]),
        agent_id="worker-a",
        continue_goal=False,
    )
    assert "owner_wake" not in paused_out
    assert str(session["session_id"]) not in controller._managed_owner_wake_sessions


def test_scheduler_consumes_one_shot_owner_wake_and_bypasses_poll_backoff() -> None:
    session = _sample_session(continue_goal=True)
    controller = _FakeController(session)
    controller._managed_owner_wake_sessions = {str(session["session_id"]): True}
    seen_owner_wakes: list[bool] = []

    def fake_advance(_service, _actor, *, cancelled=lambda: False, owner_wake: bool = False):
        del cancelled
        seen_owner_wakes.append(owner_wake)
        return None

    actor = {"session_id": str(session["session_id"]), "goal_id": "demo-goal", "agent_id": "worker-a"}
    with (
        patch("loopx.managed_runtime.scheduler.idle_for_poll", return_value=True),
        patch("loopx.capabilities.native_chat.managed_worktree.admit_idle_request", return_value={"actor": actor}),
        patch("loopx.managed_runtime.scheduler.native_goal_periodic_report_config", return_value={}),
        patch("loopx.managed_runtime.scheduler.native_agent_todos", return_value=[]),
        patch("loopx.capabilities.native_chat.managed_goal_continuation.advance_idle_session", side_effect=fake_advance),
        patch("loopx.capabilities.native_chat.managed_goal_continuation.continuation_status", return_value={"state": "no_new_work"}),
        patch("loopx.capabilities.native_chat.managed_goal_continuation.record_check"),
    ):
        # First tick: bypasses future cache throttle and delivers owner_wake=True once.
        _process_managed_session(
            controller,
            session,
            launching=set(),
            cache=controller._steward_monitor_next_check,
            failures=controller._steward_monitor_failure_state,
            witnesses=controller._steward_monitor_failure_witnesses,
            changed=[],
        )
        assert seen_owner_wakes == [True]
        assert str(session["session_id"]) not in controller._managed_owner_wake_sessions

        # Second tick (with throttle cleared): owner_wake is back to False.
        controller._steward_monitor_next_check.clear()
        _process_managed_session(
            controller,
            session,
            launching=set(),
            cache=controller._steward_monitor_next_check,
            failures=controller._steward_monitor_failure_state,
            witnesses=controller._steward_monitor_failure_witnesses,
            changed=[],
        )
        assert seen_owner_wakes == [True, False]


def test_managed_advance_clears_scheduler_backoff_and_passes_owner_wake() -> None:
    session = _sample_session(continue_goal=True)
    controller = _FakeController(session)
    service = ManagedSessionTurn(controller)
    seen_owner_wakes: list[bool] = []

    def fake_advance(_worker, _actor, *, owner_wake: bool = False):
        seen_owner_wakes.append(owner_wake)
        return {"turn_id": "turn-1", "status": "queued"}

    actor = {"session_id": str(session["session_id"]), "goal_id": "demo-goal", "agent_id": "worker-a"}
    with (
        patch("loopx.capabilities.native_chat.managed_history.wake_turn", return_value=None),
        patch("loopx.capabilities.native_chat.managed_worktree.admit_idle_request", return_value={"actor": actor}),
        patch("loopx.capabilities.native_chat.managed_goal_continuation.advance_idle_session", side_effect=fake_advance),
    ):
        turn, created = service.advance(
            str(session["session_id"]),
            agent_id="worker-a",
            operation_id="op-owner-wake-advance-1",
        )

    assert created is True
    assert turn["turn_id"] == "turn-1"
    assert seen_owner_wakes == [True]
    assert f"session.{session['session_id']}" not in controller._steward_monitor_next_check
    assert str(session["session_id"]) not in controller._steward_monitor_idle_streak
