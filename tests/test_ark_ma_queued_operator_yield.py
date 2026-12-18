"""Tests for cooperative queue-aware yield advisories on Ark Managed Agent self-hosted tool rounds."""

from __future__ import annotations

from contextlib import nullcontext
import json
from pathlib import Path
import threading
from typing import Any

import pytest

from loopx.capabilities.native_chat.steward_turn_execution import (
    _build_queued_operator_yield_notice,
)
from loopx.chat.ark_ma_chat_adapter import ArkMaChatAdapter
from loopx.control_plane.turn_driver.ark_ma_http_transport import (
    ArkMaClientError,
    ArkMaHttpClient,
)


class _MultiRoundToolClient(ArkMaHttpClient):
    """In-memory stub simulating a 3-round self-hosted tool loop before end_turn."""

    def __init__(self, *, fail_round_post: int | None = None) -> None:
        super().__init__(
            base_url="https://example.invalid/api/v3",
            environ={"ARK_API_KEY": "synthetic-key"},
            poll_interval_seconds=0.005,
        )
        self.fail_round_post = fail_round_post
        self.tool_result_posts: list[list[dict[str, Any]]] = []
        self._phase = 0
        self._events: list[dict[str, Any]] = []

    def _request_json(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        if method == "POST":
            body = kwargs.get("body") or {}
            events = list(body.get("events") or [])
            first_type = str((events[0] if events else {}).get("type") or "")
            if first_type == "user.message":
                self._phase = 1
                self._events = [
                    {"id": "evt-u-1", "type": "user.message", "content": events[0].get("content")},
                    {"id": "evt-tu-1", "type": "agent.tool_use", "name": "read", "input": {"path": "a.txt"}},
                    {
                        "id": "evt-ra-1",
                        "type": "session.status_idle",
                        "stop_reason": {"type": "requires_action", "event_ids": ["evt-tu-1"]},
                    },
                ]
                return {"data": [{"id": "evt-u-1"}]}
            if first_type == "user.tool_result":
                round_num = len(self.tool_result_posts) + 1
                if self.fail_round_post == round_num:
                    raise ArkMaClientError("synthetic post failure", failure_kind="contract_rejected")
                self.tool_result_posts.append(events)
                if round_num < 3:
                    next_num = round_num + 1
                    tr_id = f"evt-tr-{round_num}"
                    self._events = [
                        {"id": tr_id, **events[0]},
                        {
                            "id": f"evt-tu-{next_num}",
                            "type": "agent.tool_use",
                            "name": "read",
                            "input": {"path": "a.txt"},
                        },
                        {
                            "id": f"evt-ra-{next_num}",
                            "type": "session.status_idle",
                            "stop_reason": {"type": "requires_action", "event_ids": [f"evt-tu-{next_num}"]},
                        },
                    ]
                    return {"data": [{"id": tr_id}]}
                tr_id = f"evt-tr-{round_num}"
                self._events = [
                    {"id": tr_id, **events[0]},
                    {"id": "evt-msg-final", "type": "agent.message", "content": [{"type": "text", "text": "done"}]},
                    {"id": "evt-idle-final", "type": "session.status_idle", "stop_reason": {"type": "end_turn"}},
                ]
                return {"data": [{"id": tr_id}]}
            return {"data": []}
        if path.split("?", 1)[0].endswith("/events"):
            return {"data": list(self._events), "has_more": False}
        return {"id": "sesn-yield", "status": "idle"}


def test_tool_round_empty_queue_leaves_tool_result_unchanged() -> None:
    client = _MultiRoundToolClient()
    events = client.send_turn_events(
        session_id="sesn-yield",
        text="run autonomous task",
        tool_executor=lambda _ev, _rem: ("tool output", False),
        pending_queue_notice=lambda: None,
    )
    assert any(ev.get("type") == "agent.message" for ev in events)
    assert len(client.tool_result_posts) == 3
    for posted_round in client.tool_result_posts:
        assert len(posted_round) == 1
        assert posted_round[0]["content"] == [{"type": "text", "text": "tool output"}]


def test_tool_round_deduplicates_yield_notice_and_re_notifies_on_new_queued_turn() -> None:
    client = _MultiRoundToolClient()
    notices = [
        "[LoopX Runtime Notice] 1 queued operator message(s) (queue_head=aaaa1111, queue_tail=aaaa1111)",
        "[LoopX Runtime Notice] 1 queued operator message(s) (queue_head=aaaa1111, queue_tail=aaaa1111)",
        "[LoopX Runtime Notice] 2 queued operator message(s) (queue_head=aaaa1111, queue_tail=bbbb2222)",
    ]
    idx = {"n": 0}

    def next_notice() -> str | None:
        val = notices[min(idx["n"], len(notices) - 1)]
        idx["n"] += 1
        return val

    client.send_turn_events(
        session_id="sesn-yield",
        text="run autonomous task",
        tool_executor=lambda _ev, _rem: ("tool output", False),
        pending_queue_notice=next_notice,
    )
    assert len(client.tool_result_posts) == 3
    # Round 1: first notice injected.
    assert len(client.tool_result_posts[0][0]["content"]) == 2
    assert "queue_tail=aaaa1111" in client.tool_result_posts[0][0]["content"][1]["text"]
    # Round 2: identical queue state -> deduplicated (no duplicate notice).
    assert len(client.tool_result_posts[1][0]["content"]) == 1
    # Round 3: new operator message arrived -> updated notice injected once.
    assert len(client.tool_result_posts[2][0]["content"]) == 2
    assert "2 queued operator message(s)" in client.tool_result_posts[2][0]["content"][1]["text"]
    assert "queue_tail=bbbb2222" in client.tool_result_posts[2][0]["content"][1]["text"]


def test_tool_round_callback_exception_fails_open() -> None:
    client = _MultiRoundToolClient()

    def broken_notice() -> str | None:
        raise RuntimeError("transient store error")

    events = client.send_turn_events(
        session_id="sesn-yield",
        text="run autonomous task",
        tool_executor=lambda _ev, _rem: ("tool output", False),
        pending_queue_notice=broken_notice,
    )
    assert any(ev.get("type") == "agent.message" for ev in events)
    assert len(client.tool_result_posts) == 3
    for posted_round in client.tool_result_posts:
        assert posted_round[0]["content"] == [{"type": "text", "text": "tool output"}]


def test_tool_round_failed_post_does_not_advance_notice_watermark() -> None:
    client = _MultiRoundToolClient(fail_round_post=1)
    watermark = [""]
    with pytest.raises(ArkMaClientError):
        client._execute_requires_action_round(
            session_id="sesn-yield",
            quoted="sesn-yield",
            session_thread_id=None,
            requires_action_ids=["evt-tu-1"],
            tool_use_by_id={"evt-tu-1": {"id": "evt-tu-1", "name": "read", "input": {}}},
            submitted_tool_use_ids=set(),
            collected=[],
            seen_ids=set(),
            tool_executor=lambda _ev, _rem: ("ok", False),
            cancel_event=None,
            detach_event=None,
            deadline=None,
            remaining_fn=lambda: None,
            pending_queue_notice=lambda: "[LoopX Runtime Notice] 1 queued operator message(s)",
            last_injected_notice=watermark,
        )
    assert watermark == [""]


def test_build_queued_operator_yield_notice_filters_origins_and_is_public_safe() -> None:
    class _StubStore:
        def __init__(self, rows: list[dict[str, Any]]) -> None:
            self._rows = rows

        def queued_turns(self, session_id: str) -> list[dict[str, Any]]:
            assert session_id == "sess-1"
            return list(self._rows)

    # Only native_loopx items queued -> no operator yield notice.
    assert _build_queued_operator_yield_notice(
        _StubStore([{"turn_id": "aaaa111122223333", "origin": "native_loopx", "message": "internal"}]),
        "sess-1",
    ) is None

    # Mixed queue with interactive lark + web turns -> notice counts only interactive items and never leaks bodies.
    secret = "PRIVATE_OPERATOR_MESSAGE_BODY_DO_NOT_LEAK"
    notice = _build_queued_operator_yield_notice(
        _StubStore(
            [
                {"turn_id": "0000aaaa11112222", "origin": "native_loopx", "message": "bg"},
                {"turn_id": "1111bbbb33334444", "origin": "lark", "message": secret},
                {"turn_id": "2222cccc55556666", "origin": "web", "message": secret},
            ]
        ),
        "sess-1",
    )
    assert notice is not None
    assert "2 queued operator message(s)" in notice
    assert "queue_head=1111bbbb" in notice
    assert "queue_tail=2222cccc" in notice
    assert secret not in notice

    # Broken store fails open cleanly.
    class _BrokenStore:
        def queued_turns(self, _session_id: str) -> list[dict[str, Any]]:
            raise OSError("lock busy")

    assert _build_queued_operator_yield_notice(_BrokenStore(), "sess-1") is None

    class _MissingSessionStore:
        def queued_turns(self, _session_id: str) -> list[dict[str, Any]]:
            raise KeyError("missing session")

    assert _build_queued_operator_yield_notice(_MissingSessionStore(), "sess-missing") is None


def test_cancel_during_pending_queue_notice_interrupts_without_posting_tool_result() -> None:
    posted_event_types: list[str] = []

    class _TrackingClient(_MultiRoundToolClient):
        def _request_json(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
            if method == "POST":
                body = kwargs.get("body") or {}
                for ev in body.get("events") or []:
                    posted_event_types.append(str(ev.get("type") or ""))
            return super()._request_json(method, path, **kwargs)

    client = _TrackingClient()
    cancel_event = threading.Event()
    watermark = [""]

    def cancel_during_queue_read() -> str | None:
        cancel_event.set()
        return "[LoopX Runtime Notice] 1 queued operator message(s) (queue_head=1111aaaa, queue_tail=1111aaaa)"

    resumed, new_anchor = client._execute_requires_action_round(
        session_id="sesn-yield",
        quoted="sesn-yield",
        session_thread_id=None,
        requires_action_ids=["evt-tu-1"],
        tool_use_by_id={"evt-tu-1": {"id": "evt-tu-1", "name": "read", "input": {}}},
        submitted_tool_use_ids=set(),
        collected=[],
        seen_ids=set(),
        tool_executor=lambda _ev, _rem: ("tool output", False),
        cancel_event=cancel_event,
        detach_event=None,
        deadline=None,
        remaining_fn=lambda: None,
        pending_queue_notice=cancel_during_queue_read,
        last_injected_notice=watermark,
    )
    assert resumed is False
    assert new_anchor is None
    assert posted_event_types == ["user.interrupt"]
    assert client.tool_result_posts == []
    assert watermark == [""]


def test_missing_session_key_error_in_pending_queue_notice_fails_open() -> None:
    client = _MultiRoundToolClient()

    def missing_session_notice() -> str | None:
        raise KeyError("session not found")

    events = client.send_turn_events(
        session_id="sesn-yield",
        text="run autonomous task",
        tool_executor=lambda _ev, _rem: ("tool output", False),
        pending_queue_notice=missing_session_notice,
    )
    assert any(ev.get("type") == "agent.message" for ev in events)
    assert len(client.tool_result_posts) == 3
    for posted_round in client.tool_result_posts:
        assert posted_round[0]["content"] == [{"type": "text", "text": "tool output"}]


def test_adapter_forwards_notice_only_when_tools_enabled_and_keeps_steering_honest(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("fixture", encoding="utf-8")
    client = _MultiRoundToolClient()
    adapter = ArkMaChatAdapter(
        work_dir=tmp_path,
        client=client,
        ark_agent_id="agent-yield",
        environment_id="env-yield",
        session_id="sesn-yield",
        self_hosted_tools=True,
    )
    adapter._launch_guard = nullcontext
    assert adapter.capabilities()["steering"] is False

    policy = {
        "type": "remote_managed_sandbox",
        "sandboxEnforced": True,
        "readOnlyEnforced": True,
        "admittedWriteScope": "read_only_advisory",
        "workspacePath": str(tmp_path),
    }
    calls: list[int] = []

    def observe_notice() -> str | None:
        calls.append(1)
        return "[LoopX Runtime Notice] 1 queued operator message(s) (queue_head=97fd2b58, queue_tail=97fd2b58)"

    # Normal autonomous turn forwards notice.
    resp = adapter.start_native_task_turn(
        "do work",
        None,
        policy,
        pending_queue_notice=observe_notice,
    )
    assert resp["message"] == "done"
    assert len(calls) == 3
    assert "queue_head=97fd2b58" in json.dumps(client.tool_result_posts[0])
    assert len(client.tool_result_posts[1][0]["content"]) == 1

    # Contract reformat pass (disable_tools=True) must NOT inject yield notices.
    client2 = _MultiRoundToolClient()
    adapter2 = ArkMaChatAdapter(
        work_dir=tmp_path,
        client=client2,
        ark_agent_id="agent-yield",
        environment_id="env-yield",
        session_id="sesn-yield",
        self_hosted_tools=True,
    )
    adapter2._launch_guard = nullcontext
    calls2: list[int] = []
    adapter2.start_native_task_turn(
        "reformat json",
        None,
        policy,
        disable_tools=True,
        pending_queue_notice=lambda: (calls2.append(1) or "[LoopX Runtime Notice] should not run"),
    )
    assert calls2 == []
    assert all(len(r[0]["content"]) == 1 for r in client2.tool_result_posts)
