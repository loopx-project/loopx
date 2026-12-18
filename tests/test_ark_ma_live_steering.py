"""Unit tests for state-aware live mid-turn steering on Ark Managed Agent sessions."""

from __future__ import annotations

from contextlib import nullcontext
from datetime import datetime, timezone
import json
from pathlib import Path
import threading
import time
from typing import Any

import pytest

from loopx.capabilities.native_chat.queued_admission import reconcile_steering_delivery
from loopx.chat.ark_ma_chat_adapter import (
    ARK_MA_CHAT_ADAPTER_KIND,
    ArkMaChatAdapter,
    format_ark_ma_upstream_turn_id,
)
from loopx.chat_agent import CodexChatAgentError
from loopx.chat_runtime import ChatRuntimeController
from loopx.chat_store import CHAT_SESSION_MODE_MANAGED, ChatSessionStore
from loopx.control_plane.turn_driver.ark_ma_http_transport import (
    ArkMaClientError,
    ArkMaHttpClient,
)
from loopx.control_plane.turn_driver.ark_ma_turn_host import (
    ArkMaSubprocessClient,
    reduce_ark_ma_turn_events,
)


class _StateAwareFakeArkMaClient(ArkMaHttpClient):
    """In-memory Ark MA HTTP client modeling running vs requires_action steering rules."""

    def __init__(
        self,
        *,
        mode: str = "running",
        reject_first_direct_steer_with_requires_action: bool = False,
        hold_running_until_steered: bool = False,
    ) -> None:
        super().__init__(
            base_url="https://example.invalid/api/v3",
            environ={"ARK_API_KEY": "synthetic-key"},
            poll_interval_seconds=0.01,
        )
        self.mode = mode
        self.reject_first_direct_steer_with_requires_action = reject_first_direct_steer_with_requires_action
        self.hold_running_until_steered = hold_running_until_steered
        self._state_lock = threading.Lock()
        self.posted_log: list[tuple[str, dict[str, Any]]] = []
        self.events: list[dict[str, Any]] = []
        self.session_status = "idle"
        self.turn_started = threading.Event()
        self.steered_received = threading.Event()
        self.release_running_turn = threading.Event()
        self.release_tool = threading.Event()
        self.tool_entered = threading.Event()
        self.requires_action_ready = threading.Event()
        self._pending_tool_use_id: str | None = None
        self._rejected_once = False
        self._seq = 0

    def _next_id(self, prefix: str) -> str:
        self._seq += 1
        return f"{prefix}-{self._seq}"

    def _request_json(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        with self._state_lock:
            if method == "POST" and path.endswith("/events"):
                body = kwargs.get("body") or {}
                ev_list = list(body.get("events") or [])
                first = ev_list[0] if ev_list else {}
                ev_type = str(first.get("type") or "")
                self.posted_log.append((ev_type, first))

                if ev_type == "user.message":
                    # Initial turn dispatch when session is idle
                    if self.session_status == "idle" and not self.events:
                        ev_id = self._next_id("evt-u")
                        self.events.append(
                            {
                                "id": ev_id,
                                "type": "user.message",
                                "content": first.get("content"),
                                "created_at": "2026-12-18T08:00:01Z",
                            }
                        )
                        self.session_status = "running"
                        if self.mode == "requires_action":
                            self._pending_tool_use_id = "evt-tu-1"
                            self.events.extend(
                                [
                                    {
                                        "id": "evt-tu-1",
                                        "type": "agent.tool_use",
                                        "name": "read",
                                        "input": {"path": "note.txt"},
                                        "created_at": "2026-12-18T08:00:02Z",
                                    },
                                    {
                                        "id": "evt-ra-1",
                                        "type": "session.status_idle",
                                        "stop_reason": {
                                            "type": "requires_action",
                                            "event_ids": ["evt-tu-1"],
                                        },
                                        "created_at": "2026-12-18T08:00:03Z",
                                    },
                                ]
                            )
                            self.session_status = "idle"
                        self.turn_started.set()
                        return {"data": [{"id": ev_id}]}

                    # Mid-turn steering user.message
                    if self.reject_first_direct_steer_with_requires_action and not self._rejected_once:
                        self._rejected_once = True
                        self._pending_tool_use_id = "evt-tu-1"
                        self.events.extend(
                            [
                                {
                                    "id": "evt-tu-1",
                                    "type": "agent.tool_use",
                                    "name": "read",
                                    "input": {"path": "note.txt"},
                                    "created_at": "2026-12-18T08:00:02Z",
                                },
                                {
                                    "id": "evt-ra-1",
                                    "type": "session.status_idle",
                                    "stop_reason": {
                                        "type": "requires_action",
                                        "event_ids": ["evt-tu-1"],
                                    },
                                    "created_at": "2026-12-18T08:00:03Z",
                                },
                            ]
                        )
                        self.session_status = "idle"
                        self.requires_action_ready.set()
                        raise ArkMaClientError(
                            "Ark MA HTTP POST /sessions/sesn-1/events returned 400: "
                            '{"error":{"code":"RequiresActionRejected","message":"waiting on responses to events [evt-tu-1]"}}',
                            failure_kind="contract_rejected",
                            http_status=400,
                        )
                    if self._pending_tool_use_id is not None:
                        raise ArkMaClientError(
                            "Ark MA HTTP POST /sessions/sesn-1/events returned 400: "
                            '{"error":{"code":"RequiresActionRejected","message":"waiting on responses to events"}}',
                            failure_kind="contract_rejected",
                            http_status=400,
                        )
                    ev_id = self._next_id("evt-steer")
                    steer_text = ""
                    content = first.get("content")
                    if isinstance(content, list) and content:
                        steer_text = str(content[-1].get("text") or "")
                    self.events.append(
                        {
                            "id": ev_id,
                            "type": "user.message",
                            "content": first.get("content"),
                            "created_at": "2026-12-18T08:00:05Z",
                        }
                    )
                    self.events.extend(
                        [
                            {
                                "id": self._next_id("evt-agent"),
                                "type": "agent.message",
                                "content": [{"type": "text", "text": f"ACK_STEER:{steer_text}"}],
                                "created_at": "2026-12-18T08:00:06Z",
                            },
                            {
                                "id": self._next_id("evt-idle"),
                                "type": "session.status_idle",
                                "stop_reason": {"type": "end_turn"},
                                "created_at": "2026-12-18T08:00:07Z",
                            },
                        ]
                    )
                    self.session_status = "idle"
                    self.steered_received.set()
                    return {"data": [{"id": ev_id}]}

                if ev_type == "user.tool_result":
                    tr_id = self._next_id("evt-tr")
                    self._pending_tool_use_id = None
                    self.events.append(
                        {
                            "id": tr_id,
                            "type": "user.tool_result",
                            "tool_use_id": first.get("tool_use_id"),
                            "content": first.get("content"),
                            "created_at": "2026-12-18T08:00:04Z",
                        }
                    )
                    self.session_status = "running"
                    return {"data": [{"id": tr_id}]}

                return {"data": []}

            if method == "GET" and path.split("?", 1)[0].endswith("/events"):
                if (
                    self.mode == "running"
                    and not self.hold_running_until_steered
                    and self.release_running_turn.is_set()
                    and self.session_status == "running"
                ):
                    self.events.extend(
                        [
                            {
                                "id": self._next_id("evt-agent"),
                                "type": "agent.message",
                                "content": [{"type": "text", "text": "completed without steer"}],
                                "created_at": "2026-12-18T08:00:08Z",
                            },
                            {
                                "id": self._next_id("evt-idle"),
                                "type": "session.status_idle",
                                "stop_reason": {"type": "end_turn"},
                                "created_at": "2026-12-18T08:00:09Z",
                            },
                        ]
                    )
                    self.session_status = "idle"
                return {"data": list(self.events), "has_more": False}

            return {"id": "sesn-steer-1", "status": self.session_status}


def test_running_state_direct_live_steering_lands_in_same_turn(tmp_path: Path) -> None:
    client = _StateAwareFakeArkMaClient(mode="running", hold_running_until_steered=True)
    adapter = ArkMaChatAdapter(
        work_dir=tmp_path,
        client=client,
        ark_agent_id="agent-demo",
        session_id="sesn-steer-1",
        self_hosted_tools=False,
    )
    assert adapter.capabilities()["steering"] is True

    emitted_turn_ids: list[str] = []
    anchor_seen = threading.Event()
    turn_result: dict[str, Any] = {}
    turn_errors: list[Exception] = []

    def on_event(kind: str, payload: dict[str, Any]) -> None:
        if kind == "turn.started" and payload.get("upstream_turn_id"):
            tid = str(payload["upstream_turn_id"])
            emitted_turn_ids.append(tid)
            if tid.startswith("arkma:"):
                anchor_seen.set()

    def run_turn() -> None:
        try:
            turn_result.update(adapter.start_turn("initial prompt", on_event))
        except Exception as exc:  # pragma: no cover - surfaced by assertion below
            turn_errors.append(exc)

    worker = threading.Thread(target=run_turn, daemon=True)
    worker.start()
    assert anchor_seen.wait(timeout=3.0)

    steer_receipt = adapter.steer_turn("switch priority now", emitted_turn_ids[-1], "cid-1")
    assert steer_receipt["landed"] == "steered"
    assert steer_receipt["delivery_mode"] == "mid_turn_steer"
    assert steer_receipt["turn_id"] == emitted_turn_ids[-1]
    assert steer_receipt["event_id"].startswith("evt-steer-")

    worker.join(timeout=5.0)
    assert not worker.is_alive()
    assert not turn_errors
    assert "ACK_STEER:switch priority now" in str(turn_result.get("message") or "")
    assert [kind for kind, _ in client.posted_log] == ["user.message", "user.message"]


def test_requires_action_defers_steer_and_flushes_immediately_after_tool_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _StateAwareFakeArkMaClient(mode="requires_action")
    adapter = ArkMaChatAdapter(
        work_dir=tmp_path,
        client=client,
        ark_agent_id="agent-demo",
        session_id="sesn-steer-1",
        self_hosted_tools=True,
    )

    def blocking_executor(_ev: Any, _rem: float | None) -> tuple[str, bool]:
        client.tool_entered.set()
        assert client.release_tool.wait(timeout=5.0)
        return "tool-ok", False

    monkeypatch.setattr(
        "loopx.chat.ark_ma_chat_adapter.build_workspace_self_hosted_tool_executor",
        lambda **_kw: blocking_executor,
    )

    emitted_turn_ids: list[str] = []
    turn_result: dict[str, Any] = {}
    turn_errors: list[Exception] = []

    def on_event(kind: str, payload: dict[str, Any]) -> None:
        if kind == "turn.started" and payload.get("upstream_turn_id"):
            emitted_turn_ids.append(str(payload["upstream_turn_id"]))

    worker = threading.Thread(
        target=lambda: turn_result.update(adapter.start_turn("run tool task", on_event)),
        daemon=True,
    )
    worker.start()
    assert client.tool_entered.wait(timeout=3.0)

    steer_out: dict[str, Any] = {}
    steer_errors: list[Exception] = []

    def do_steer() -> None:
        try:
            steer_out.update(adapter.steer_turn("steer during tool", emitted_turn_ids[-1], "cid-2"))
        except Exception as exc:  # pragma: no cover
            steer_errors.append(exc)

    steer_thread = threading.Thread(target=do_steer, daemon=True)
    steer_thread.start()

    # Wait briefly to confirm steer is buffered and does NOT post user.message while tool is still running.
    time.sleep(0.08)
    assert steer_thread.is_alive()
    assert [kind for kind, _ in client.posted_log] == ["user.message"]

    client.release_tool.set()
    steer_thread.join(timeout=5.0)
    worker.join(timeout=5.0)

    assert not steer_errors
    assert not turn_errors
    assert steer_out["landed"] == "steered"
    assert steer_out["delivery_mode"] == "mid_turn_steer"
    assert [kind for kind, _ in client.posted_log] == [
        "user.message",
        "user.tool_result",
        "user.message",
    ]
    assert "ACK_STEER:steer during tool" in str(turn_result.get("message") or "")


def test_requires_action_rejected_race_recovers_via_post_tool_result_flush(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = _StateAwareFakeArkMaClient(
        mode="running",
        reject_first_direct_steer_with_requires_action=True,
        hold_running_until_steered=True,
    )
    adapter = ArkMaChatAdapter(
        work_dir=tmp_path,
        client=client,
        ark_agent_id="agent-demo",
        session_id="sesn-steer-1",
        self_hosted_tools=True,
    )

    monkeypatch.setattr(
        "loopx.chat.ark_ma_chat_adapter.build_workspace_self_hosted_tool_executor",
        lambda **_kw: (lambda _ev, _rem: ("race-tool-ok", False)),
    )

    emitted_turn_ids: list[str] = []
    anchor_seen = threading.Event()
    turn_result: dict[str, Any] = {}

    def on_event(kind: str, payload: dict[str, Any]) -> None:
        if kind == "turn.started" and payload.get("upstream_turn_id"):
            tid = str(payload["upstream_turn_id"])
            emitted_turn_ids.append(tid)
            if tid.startswith("arkma:"):
                anchor_seen.set()

    worker = threading.Thread(
        target=lambda: turn_result.update(adapter.start_turn("initial race prompt", on_event)),
        daemon=True,
    )
    worker.start()
    assert anchor_seen.wait(timeout=3.0)

    # First direct POST hits 400 RequiresActionRejected; client must queue and flush right after user.tool_result.
    receipt = adapter.steer_turn("race steer message", emitted_turn_ids[-1], "cid-race")
    assert receipt["landed"] == "steered"
    assert receipt["delivery_mode"] == "mid_turn_steer"

    worker.join(timeout=5.0)
    assert not worker.is_alive()
    assert [kind for kind, _ in client.posted_log] == [
        "user.message",
        "user.message",  # rejected 400 RequiresActionRejected
        "user.tool_result",
        "user.message",  # flushed immediately after tool_result
    ]
    assert "ACK_STEER:race steer message" in str(turn_result.get("message") or "")


def test_steer_rejects_mismatch_closed_subprocess_and_timeout_without_ghost_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Subprocess client honestly advertises steering=False and rejects steer_turn.
    sub_adapter = ArkMaChatAdapter(
        work_dir=tmp_path,
        client=ArkMaSubprocessClient(cli_executable="ark-cli"),
        ark_agent_id="agent-sub",
        session_id="sesn-sub-1",
    )
    assert sub_adapter.capabilities()["steering"] is False
    with pytest.raises(CodexChatAgentError) as sub_exc:
        sub_adapter.steer_turn("hello", "arkma:sesn-sub-1:evt-1")
    assert sub_exc.value.error_code == "steer_unsupported"

    # 2. Idle HTTP adapter rejects turn mismatch without HTTP calls.
    client = _StateAwareFakeArkMaClient(mode="requires_action")
    adapter = ArkMaChatAdapter(
        work_dir=tmp_path,
        client=client,
        ark_agent_id="agent-demo",
        session_id="sesn-steer-1",
        self_hosted_tools=True,
    )
    with pytest.raises(CodexChatAgentError) as mismatch_exc:
        adapter.steer_turn("hello", "arkma:sesn-steer-1:wrong-anchor")
    assert mismatch_exc.value.error_code == "steer_turn_mismatch"
    assert client.posted_log == []

    # 3. Timeout while waiting on slow tool removes queued steer so no ghost POST happens later.
    def slow_executor(_ev: Any, _rem: float | None) -> tuple[str, bool]:
        client.tool_entered.set()
        assert client.release_tool.wait(timeout=5.0)
        return "slow-ok", False

    monkeypatch.setattr(
        "loopx.chat.ark_ma_chat_adapter.build_workspace_self_hosted_tool_executor",
        lambda **_kw: slow_executor,
    )
    adapter.timeout_sec = 0.08
    emitted: list[str] = []
    worker = threading.Thread(
        target=lambda: adapter.start_turn(
            "slow tool",
            lambda kind, payload: emitted.append(str(payload["upstream_turn_id"]))
            if kind == "turn.started" and payload.get("upstream_turn_id")
            else None,
        ),
        daemon=True,
    )
    # Give turn itself plenty of deadline while timing out the steer call directly via client.
    adapter.timeout_sec = 10.0
    worker.start()
    assert client.tool_entered.wait(timeout=3.0)

    with pytest.raises(ArkMaClientError) as timeout_exc:
        client.steer_active_turn(
            session_id="sesn-steer-1",
            text="should expire before flush",
            timeout_seconds=0.05,
        )
    assert timeout_exc.value.failure_kind == "executor_timeout"

    # Now release tool and cancel turn cleanly; timed-out steer must NOT be posted after tool_result!
    client.release_tool.set()
    time.sleep(0.05)
    adapter.interrupt_turn()
    worker.join(timeout=5.0)
    assert all(
        "should expire before flush" not in json.dumps(payload)
        for _kind, payload in client.posted_log
    )


def test_consume_polled_events_and_reducer_handle_multi_user_message_same_turn() -> None:
    client = ArkMaHttpClient(
        base_url="https://example.invalid/api/v3",
        environ={"ARK_API_KEY": "synthetic-key"},
    )
    events = [
        {"id": "evt-tr-1", "type": "user.tool_result", "tool_use_id": "evt-tu-1", "created_at": "2026-12-18T08:00:01Z"},
        {
            "id": "evt-steer-1",
            "type": "user.message",
            "content": [{"type": "text", "text": "mid-turn steer"}],
            "created_at": "2026-12-18T08:00:02Z",
        },
        {
            "id": "evt-agent-1",
            "type": "agent.message",
            "content": [{"type": "text", "text": "Handled both original task and mid-turn steer."}],
            "created_at": "2026-12-18T08:00:03Z",
        },
        {
            "id": "evt-idle-1",
            "type": "session.status_idle",
            "stop_reason": {"type": "end_turn"},
            "created_at": "2026-12-18T08:00:04Z",
        },
        # Next turn on the same page must be excluded after end_turn.
        {
            "id": "evt-next-turn",
            "type": "user.message",
            "content": [{"type": "text", "text": "future turn"}],
            "created_at": "2026-12-18T08:00:05Z",
        },
    ]
    collected: list[dict[str, Any]] = []
    anchor_seen, terminal_seen, requires_action_ids, saw_non_action = client._consume_polled_events(
        events,
        seen_ids={"evt-old-0"},
        emitted_ids=set(),
        anchor_event_id="evt-tr-1",
        anchor_seen=False,
        collected=collected,
        on_event=None,
        tool_use_by_id={},
        submitted_tool_use_ids=set(),
        has_tool_executor=True,
    )
    assert anchor_seen is True
    assert terminal_seen is True
    assert saw_non_action is True
    assert requires_action_ids == []
    assert [ev["id"] for ev in collected] == ["evt-tr-1", "evt-steer-1", "evt-agent-1", "evt-idle-1"]
    summary = reduce_ark_ma_turn_events(collected)
    assert summary.assistant_text == "Handled both original task and mid-turn steer."


def test_chat_runtime_controller_live_steers_ark_ma_and_reconciles_after_anchor_advance(
    tmp_path: Path,
) -> None:
    store = ChatSessionStore(tmp_path / "chat-store")
    controller = ChatRuntimeController(store=store, codex_bin="codex")
    session = store.create_session(
        goal_id="goal-ark-rt",
        session_id="sess-ark-rt",
        session_mode=CHAT_SESSION_MODE_MANAGED,
        agent_id="ark-managed-agent",
        adapter_kind=ARK_MA_CHAT_ADAPTER_KIND,
        upstream_thread_id="sesn-steer-1",
    )
    turn, _ = store.create_turn(
        session["session_id"],
        client_turn_id="turn-active-1",
        message="initial task",
        origin="lark",
    )
    store.update_turn(
        session["session_id"],
        turn["turn_id"],
        status="running",
        upstream_turn_id=format_ark_ma_upstream_turn_id("sesn-steer-1", "evt-u-1"),
    )
    store.update_session(session["session_id"], active_turn_id=turn["turn_id"], status="busy")

    client = _StateAwareFakeArkMaClient(mode="running", hold_running_until_steered=True)
    adapter = ArkMaChatAdapter(
        work_dir=tmp_path,
        client=client,
        ark_agent_id="agent-demo",
        session_id="sesn-steer-1",
    )
    controller.adapters[session["session_id"]] = adapter

    anchor_seen = threading.Event()
    worker = threading.Thread(
        target=lambda: adapter.start_turn(
            "initial task",
            lambda kind, payload: (
                store.update_turn(
                    session["session_id"],
                    turn["turn_id"],
                    upstream_turn_id=str(payload["upstream_turn_id"]),
                ),
                anchor_seen.set(),
            )
            if kind == "turn.started" and str(payload.get("upstream_turn_id") or "").startswith("arkma:")
            else None,
        ),
        daemon=True,
    )
    worker.start()
    assert anchor_seen.wait(timeout=3.0)

    steered_turn, created = controller.steer_active_turn(
        session_id=session["session_id"],
        client_ingress_id="inbox.steer-1",
        message="adjust scope immediately",
        expected_turn_id=turn["turn_id"],
        origin="lark",
    )
    assert created is True
    assert steered_turn["turn_id"] == turn["turn_id"]

    receipt = store.steering_receipt(session["session_id"], "inbox.steer-1")
    assert receipt is not None
    assert receipt["status"] == "delivered"
    native = receipt["native_steering"]
    assert native["adapter_kind"] == ARK_MA_CHAT_ADAPTER_KIND
    assert native["landed"] == "steered"
    assert native["delivery_mode"] == "mid_turn_steer"

    # Simulate crash recovery where receipt is still pending and a tool round advanced upstream_turn_id.
    store.update_ingress_receipt(session["session_id"], "inbox.steer-1", status="pending", error_code=None)
    store.update_turn(
        session["session_id"],
        turn["turn_id"],
        upstream_turn_id=format_ark_ma_upstream_turn_id("sesn-steer-1", "evt-tr-9"),
    )
    pending_receipt = store.steering_receipt(session["session_id"], "inbox.steer-1")
    recovered = reconcile_steering_delivery(
        controller,
        store.load_session(session["session_id"]),
        pending_receipt,
    )
    assert recovered is not None
    assert recovered["turn_id"] == turn["turn_id"]
    assert store.steering_receipt(session["session_id"], "inbox.steer-1")["status"] == "delivered"

    worker.join(timeout=5.0)
    assert not worker.is_alive()


def test_managed_inbox_steering_live_steers_attached_ark_ma_http_adapter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from loopx.extensions.lark import managed_inbox_steering as mod

    inbox_dir = tmp_path / ".loopx" / "inbox" / "demo"
    inbox_dir.mkdir(parents=True, exist_ok=True)
    (inbox_dir / "events.ndjson").write_text("{}\n", encoding="utf-8")
    cfg_path = tmp_path / "route.json"
    cfg_path.write_text(
        json.dumps(
            {"schema_version": "lark_event_inbox_config_v0", "enabled": True, "inbox_dir": ".loopx/inbox/demo"}
        ),
        encoding="utf-8",
    )
    reg_path = tmp_path / "registry.json"
    reg_path.write_text("{}", encoding="utf-8")

    steered_calls: list[dict[str, Any]] = []
    delivered_receipts: list[dict[str, Any]] = []
    recorded_bindings: list[dict[str, Any]] = []

    http_adapter = ArkMaChatAdapter(
        work_dir=tmp_path,
        client=ArkMaHttpClient(
            base_url="https://example.invalid/api/v3",
            environ={"ARK_API_KEY": "synthetic-key"},
        ),
        ark_agent_id="agent-demo",
        session_id="sesn-live-1",
    )

    class _FakeStore:
        root = tmp_path / "chat"

        def load_session(self, sid: str) -> dict[str, Any]:
            return {
                "session_id": sid,
                "goal_id": "g1",
                "managed_agent_id": "agent-1",
                "continue_goal": True,
                "continuation_reply_routes": ["demo-route"],
                "active_turn_id": "turn-active",
                "adapter_kind": ARK_MA_CHAT_ADAPTER_KIND,
            }

        def turn_for_client(self, sid: str, client_id: str) -> None:
            return None

        def steering_receipt(self, sid: str, client_id: str) -> None:
            return None

    class _FakeController:
        adapters: dict[str, Any] = {"sess-1": http_adapter}
        coordination_runtime_root = tmp_path / "runtime"

        def steer_active_turn(self, **kwargs: Any) -> tuple[dict[str, Any], bool]:
            steered_calls.append(kwargs)
            return {"turn_id": "turn-active", "status": "running"}, True

        def enqueue_turn(self, **kwargs: Any) -> Any:
            raise AssertionError("enqueue_turn must not be called when HTTP Ark MA live steering is attached")

    class _FakeService:
        store = _FakeStore()
        controller = _FakeController()

        def _request(self, sid: str, agent_id: str, kind: str) -> dict[str, Any]:
            return {"session_id": sid, "agent_id": agent_id, "kind": kind}

        def admit(self, req: Any, turn: Any = None) -> None:
            return None

    now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    monkeypatch.setattr(
        mod,
        "_resolve_route_inbox",
        lambda *_a, **_kw: (reg_path, tmp_path / "runtime", {"goal_id": "g1"}, tmp_path, cfg_path),
    )
    monkeypatch.setattr(mod, "_resolve_lark_activation", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        mod,
        "inspect_lark_event_inbox",
        lambda **_kw: {
            "items": [
                {
                    "message_id": "om_live_ark_1",
                    "route_key": "demo-route",
                    "received_at": now,
                    "create_time": now,
                    "delivery_mode": "mention",
                    "requires_reply": True,
                    "text": "live steer while Ark MA is running",
                }
            ]
        },
    )
    monkeypatch.setattr(mod, "_live_mention", lambda *_a, **_kw: True)
    monkeypatch.setattr(mod, "emit_received_feedback", lambda **_kw: None)
    monkeypatch.setattr(mod, "emit_processing_feedback", lambda **_kw: None)
    monkeypatch.setattr(
        mod,
        "deliver_lark_markdown_reply",
        lambda **kwargs: delivered_receipts.append(kwargs),
    )
    monkeypatch.setattr(
        mod,
        "_record_managed_delivery_binding",
        lambda **kwargs: recorded_bindings.append(kwargs),
    )
    monkeypatch.setattr(mod, "_reconcile_turn_binding_if_terminal", lambda *_a, **_kw: None)

    session = {
        "session_id": "sess-1",
        "goal_id": "g1",
        "managed_agent_id": "agent-1",
        "managed_workspace_path": str(tmp_path),
        "continue_goal": True,
        "continuation_reply_routes": ["demo-route"],
        "active_turn_id": "turn-active",
        "adapter_kind": ARK_MA_CHAT_ADAPTER_KIND,
    }
    turn = {
        "turn_id": "turn-active",
        "status": "running",
        "origin": "lark",
        "client_turn_id": "inbox.demo-route.om_prev",
        "upstream_turn_id": "arkma:sesn-live-1:evt-u-1",
        "started_at": now,
    }
    mod.steer_running_inbox(_FakeService(), session, turn, {})
    assert len(steered_calls) == 1
    assert steered_calls[0]["session_id"] == "sess-1"
    assert steered_calls[0]["expected_turn_id"] == "turn-active"
    assert len(recorded_bindings) == 1
    assert recorded_bindings[0]["kind"] == "live_steer"
    assert len(delivered_receipts) == 1
    assert "队列" not in delivered_receipts[0]["text"]
    assert delivered_receipts[0]["finalize_reactions"] is False


def test_reducer_supersedes_pre_steer_agent_message_while_summing_usage() -> None:
    events = [
        {
            "id": "evt-u-1",
            "type": "user.message",
            "content": [{"type": "text", "text": "initial prompt"}],
        },
        {
            "id": "evt-a-1",
            "type": "agent.message",
            "content": [
                {
                    "type": "text",
                    "text": (
                        "Initial draft reply.\n"
                        "<loopx-review-json>{\"schema_version\": \"loopx_chat_agent_response_v0\", "
                        "\"message\": \"\", \"proposals\": []}</loopx-review-json>"
                    ),
                }
            ],
        },
        {
            "id": "evt-end-1",
            "type": "span.model_request_end",
            "model_id": "demo-model",
            "model_usage": {"input_tokens": 100, "output_tokens": 40},
        },
        {
            "id": "evt-steer-1",
            "type": "user.message",
            "content": [{"type": "text", "text": "include token STEER_99"}],
        },
        {
            "id": "evt-a-2",
            "type": "agent.message",
            "content": [
                {
                    "type": "text",
                    "text": (
                        "Final steered reply with STEER_99.\n"
                        "<loopx-review-json>{\"schema_version\": \"loopx_chat_agent_response_v0\", "
                        "\"message\": \"\", \"proposals\": []}</loopx-review-json>"
                    ),
                }
            ],
        },
        {
            "id": "evt-end-2",
            "type": "span.model_request_end",
            "model_id": "demo-model",
            "model_usage": {"input_tokens": 150, "output_tokens": 55},
        },
        {
            "id": "evt-idle-1",
            "type": "session.status_idle",
            "stop_reason": {"type": "end_turn"},
        },
    ]
    summary = reduce_ark_ma_turn_events(events)
    assert "STEER_99" in summary.assistant_text
    assert "Initial draft reply." not in summary.assistant_text
    assert summary.input_tokens == 250
    assert summary.output_tokens == 95
    assert summary.model_calls == 2

    # If cancelled right after mid-turn steer before any post-steer agent.message arrives, preserve prior text.
    cancelled_summary = reduce_ark_ma_turn_events(events[:4])
    assert "Initial draft reply." in cancelled_summary.assistant_text
