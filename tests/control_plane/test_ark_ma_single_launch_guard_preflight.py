from __future__ import annotations

from contextlib import contextmanager
from typing import Any, Iterator

import pytest

from loopx.control_plane.turn_driver.ark_ma_http_transport import ArkMaHttpClient


def test_send_turn_events_enters_one_shot_launch_guard_once_with_stale_requires_action() -> None:
    calls: list[tuple[str, str, Any]] = []
    list_calls = 0

    class _StubClient(ArkMaHttpClient):
        def _list_session_events(self, session_id: str, **kwargs: Any) -> list[dict[str, Any]]:
            nonlocal list_calls
            list_calls += 1
            if list_calls == 1:
                return [
                    {
                        "id": "evt-stale-1",
                        "type": "session.status_idle",
                        "stop_reason": {"type": "requires_action", "event_ids": ["tool-1"]},
                        "created_at": "2026-12-16T15:23:08Z",
                    }
                ]
            if list_calls == 2:
                return [
                    {
                        "id": "evt-stale-2",
                        "type": "session.status_idle",
                        "stop_reason": {"type": "interrupted"},
                        "created_at": "2026-12-16T16:00:38Z",
                    }
                ]
            return [
                {
                    "id": "evt-user-1",
                    "type": "user.message",
                    "content": [{"type": "text", "text": "select"}],
                },
                {
                    "id": "evt-agent-1",
                    "type": "agent.message",
                    "content": [{"type": "text", "text": "{\"todo_id\":\"todo_1\"}"}],
                },
                {
                    "id": "evt-idle-1",
                    "type": "session.status_idle",
                    "stop_reason": {"type": "end_turn"},
                },
            ]

        def interrupt_session(self, session_id: str, **kwargs: Any) -> bool:
            calls.append(("interrupt", session_id, None))
            return True

        def _request_json(
            self,
            method: str,
            path: str,
            *,
            body: Any = None,
            extra_headers: Any = None,
            deadline: Any = None,
        ) -> dict[str, Any]:
            calls.append((method, path, body))
            return {"data": [{"id": "evt-user-1"}]}

    invoked = False
    guard_entries = 0

    @contextmanager
    def one_shot_launch_guard() -> Iterator[None]:
        nonlocal invoked, guard_entries
        if invoked:
            raise ValueError("A native Turn can only dispatch one selection")
        invoked = True
        guard_entries += 1
        yield

    client = _StubClient(
        base_url="https://example.invalid/v1",
        environ={"ARK_API_KEY": "test-key"},
        poll_interval_seconds=0.01,
    )
    events = client.send_turn_events(
        session_id="sesn-test",
        text="select",
        tool_executor=lambda _ev, _rem: ("ok", False),
        launch_guard=one_shot_launch_guard,
    )
    assert guard_entries == 1
    assert calls[0][0] == "interrupt"
    assert calls[1][0] == "POST" and calls[1][1] == "/sessions/sesn-test/events"
    assert any(ev.get("type") == "agent.message" for ev in events)


def test_send_turn_events_performs_no_preflight_interrupt_when_launch_guard_rejects() -> None:
    mutated: list[str] = []

    class _StubClient(ArkMaHttpClient):
        def _list_session_events(self, session_id: str, **kwargs: Any) -> list[dict[str, Any]]:
            return [
                {
                    "id": "evt-stale-1",
                    "type": "session.status_idle",
                    "stop_reason": {"type": "requires_action", "event_ids": ["tool-1"]},
                }
            ]

        def interrupt_session(self, session_id: str, **kwargs: Any) -> bool:
            mutated.append("interrupt")
            return True

        def _request_json(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
            mutated.append(f"{method} {path}")
            return {"data": []}

    @contextmanager
    def rejecting_guard() -> Iterator[None]:
        raise PermissionError("launch denied")
        yield

    client = _StubClient(base_url="https://example.invalid/v1", environ={"ARK_API_KEY": "test-key"})
    with pytest.raises(PermissionError, match="launch denied"):
        client.send_turn_events(
            session_id="sesn-test",
            text="select",
            tool_executor=lambda _ev, _rem: ("ok", False),
            launch_guard=rejecting_guard,
        )
    assert mutated == []
