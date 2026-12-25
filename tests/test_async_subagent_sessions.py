from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from loopx.chat.async_subagent import (
    recover_pending_async_subagent_callbacks,
    settle_async_subagent_callback,
)
from loopx.chat.runtime import ChatRuntimeController
from loopx.chat.server import ChatHTTPServer, ChatRequestHandler
from loopx.chat.store import CHAT_SESSION_MODE_MANAGED, ChatSessionStore
from loopx.cli_commands.subagent import _validated_loopback_base_url


class _FakeAdapter:
    def __init__(self, session_id: str, handler) -> None:
        self.session_id = session_id
        self.upstream_thread_id = f"thread-{session_id}"
        self.current_model_id = "fake-model"
        self.model_settings: dict[str, str | None] = {
            "agent_reasoning_effort": "medium",
            "agent_service_tier": None,
        }
        self._handler = handler
        self.interrupted = threading.Event()

    def capabilities(self) -> dict[str, Any]:
        return {"adapter_kind": "fake", "streaming": True, "resume": True, "interrupt": True}

    def healthcheck(self) -> bool:
        return True

    def start_turn(self, message: str, event_sink) -> dict[str, Any]:
        return self._handler(self, message, event_sink)

    def interrupt_turn(self, turn_id: str | None = None) -> None:
        self.interrupted.set()

    def close_session(self) -> None:
        self.interrupted.set()


def _http_json(
    base_url: str,
    method: str,
    path: str,
    *,
    body: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    req_headers = {"Accept": "application/json", **(headers or {})}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        req_headers["Content-Type"] = "application/json"
    req = Request(f"{base_url}{path}", data=data, headers=req_headers, method=method)
    try:
        with urlopen(req, timeout=10) as resp:
            return int(resp.status), json.loads(resp.read().decode("utf-8"))
    except HTTPError as exc:
        return int(exc.code), json.loads(exc.read().decode("utf-8"))


def _wait_until(predicate, *, timeout: float = 10.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.02)
    raise AssertionError("Timed out waiting for condition")


def _make_harness(tmp_path: Path, adapter_handler):
    store = ChatSessionStore(tmp_path / "runtime", compact_on_init=False, startup_maintenance=False)
    controller = ChatRuntimeController(store=store, codex_bin="codex")

    def fake_start_adapter(**kwargs: Any):
        sid = str(kwargs.get("session_id") or "unknown")
        return _FakeAdapter(sid, adapter_handler)

    controller._start_adapter = fake_start_adapter  # type: ignore[method-assign]

    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.chat_store = store
    server.runtime_controller = controller
    server.registry_path = tmp_path / "registry.json"
    server.runtime_root = tmp_path / "runtime"
    server.limit = 50
    server.selected_goal_id = "goal-demo"
    server.verbose = False
    port = int(server.server_address[1])
    base_url = f"http://127.0.0.1:{port}"
    controller.local_chat_url = base_url
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def cleanup() -> None:
        controller.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)

    return store, controller, base_url, cleanup


def test_async_subagent_nonblocking_parent_callback_and_security(tmp_path: Path) -> None:
    child_started = threading.Event()
    release_child = threading.Event()
    parent_received: list[str] = []
    parent_busy_started = threading.Event()
    release_parent_busy = threading.Event()

    def handler(adapter: _FakeAdapter, message: str, _sink) -> dict[str, Any]:
        if "SLOW_CHILD" in message:
            child_started.set()
            assert release_child.wait(timeout=10)
            return {"message": "CHILD_FINDINGS_READY"}
        if "BUSY_PARENT" in message:
            parent_busy_started.set()
            assert release_parent_busy.wait(timeout=10)
            parent_received.append(message)
            return {"message": "BUSY_DONE"}
        parent_received.append(message)
        return {"message": f"PARENT_ACK:{message[:40]}"}

    store, controller, base_url, cleanup = _make_harness(tmp_path, handler)
    try:
        parent = store.create_session(
            goal_id="goal-demo",
            agent_id="agy-cli",
            adapter_kind="oar_runtime",
            upstream_thread_id="parent-thread",
            channel_id="goal.goal-demo",
            session_mode=CHAT_SESSION_MODE_MANAGED,
        )
        other_parent = store.create_session(
            goal_id="goal-demo",
            agent_id="agy-cli",
            adapter_kind="oar_runtime",
            upstream_thread_id="other-thread",
            channel_id="goal.goal-demo",
            session_mode=CHAT_SESSION_MODE_MANAGED,
        )
        parent_id = parent["session_id"]
        other_id = other_parent["session_id"]

        # Security: missing owner header -> 403; read_only: true -> 403.
        status, denied = _http_json(
            base_url,
            "POST",
            f"/api/chat/sessions/{parent_id}/subagents",
            body={"role": "Reviewer", "prompt": "SLOW_CHILD"},
        )
        assert status == 403
        assert denied["error_code"] == "owner_required"

        status, ro_denied = _http_json(
            base_url,
            "POST",
            f"/api/chat/sessions/{parent_id}/subagents",
            body={"role": "Reviewer", "prompt": "SLOW_CHILD", "read_only": True},
            headers={"X-LoopX-Local-Owner": "1"},
        )
        assert status == 403
        assert ro_denied["error_code"] == "read_only_forbidden"

        # Spawn child — returns immediately while child is still blocked on release_child!
        started_at = time.monotonic()
        status, spawned = _http_json(
            base_url,
            "POST",
            f"/api/chat/sessions/{parent_id}/subagents",
            body={
                "role": "Deep Reviewer",
                "prompt": "SLOW_CHILD",
                "agent_id": "codex",
                "model": "o3",
                "workspace_path": str(tmp_path),
            },
            headers={"X-LoopX-Local-Owner": "1"},
        )
        elapsed = time.monotonic() - started_at
        assert status == 201
        assert elapsed < 2.0
        child_id = spawned["child_session_id"]
        assert child_started.wait(timeout=5)

        # User chats freely in parent WHILE child is STILL running!
        parent_turn, _ = controller.submit_turn(
            session_id=parent_id,
            client_turn_id="parent-free-chat-1",
            message="User follow-up while child runs",
            work_dir=tmp_path,
            objective="Goal: goal-demo",
        )
        finished_parent_turn = controller.wait_for_turn(
            session_id=parent_id, turn_id=parent_turn["turn_id"], timeout_sec=5
        )
        assert finished_parent_turn["status"] == "completed"
        assert any("User follow-up while child runs" in m for m in parent_received)

        # Cross-parent isolation: GET and cancel under another parent return 404.
        cross_status, _ = _http_json(
            base_url, "GET", f"/api/chat/sessions/{other_id}/subagents/{child_id}"
        )
        assert cross_status == 404
        cross_cancel, _ = _http_json(
            base_url,
            "POST",
            f"/api/chat/sessions/{other_id}/subagents/{child_id}/cancel",
            body={},
            headers={"X-LoopX-Local-Owner": "1"},
        )
        assert cross_cancel == 404

        # List shows child running right now.
        list_status, listed = _http_json(base_url, "GET", f"/api/chat/sessions/{parent_id}/subagents")
        assert list_status == 200
        assert listed["active_count"] == 1
        assert listed["subagents"][0]["child_session_id"] == child_id
        assert listed["subagents"][0]["status"] == "running"

        # Now release child -> durable callback delivers exactly ONCE to parent!
        release_child.set()
        _wait_until(
            lambda: any(
                "[LoopX Subagent Result]" in msg and "CHILD_FINDINGS_READY" in msg
                for msg in parent_received
            )
        )
        _wait_until(
            lambda: (store.load_session(child_id) or {}).get("async_subagent", {}).get("callback_state")
            == "delivered"
        )
        # Re-invoking settlement is a strict no-op (no double delivery!).
        child_turn_id = spawned["child_turn_id"]
        second = settle_async_subagent_callback(controller, child_id, child_turn_id)
        assert second is not None and second["action"] == "noop_already_settled"
        cb_messages = [m for m in parent_received if "[LoopX Subagent Result]" in m]
        assert len(cb_messages) == 1

        # Busy-parent enqueue path: child finishes while parent holds an active turn.
        child_started.clear()
        release_child.clear()
        status2, spawned2 = _http_json(
            base_url,
            "POST",
            f"/api/chat/sessions/{parent_id}/subagents",
            body={"role": "Queued Child", "prompt": "SLOW_CHILD", "workspace_path": str(tmp_path)},
            headers={"X-LoopX-Local-Owner": "1"},
        )
        assert status2 == 201
        child2_id = spawned2["child_session_id"]
        assert child_started.wait(timeout=5)

        busy_turn, _ = controller.submit_turn(
            session_id=parent_id,
            client_turn_id="parent-busy-turn",
            message="BUSY_PARENT",
            work_dir=tmp_path,
            objective="Goal: goal-demo",
        )
        assert parent_busy_started.wait(timeout=5)
        release_child.set()
        _wait_until(
            lambda: (store.load_session(child2_id) or {}).get("async_subagent", {}).get("callback_state")
            == "delivered"
        )
        # Parent busy turn is NOT disrupted; release it so queued callback executes right after.
        release_parent_busy.set()
        assert (
            controller.wait_for_turn(session_id=parent_id, turn_id=busy_turn["turn_id"], timeout_sec=5)[
                "status"
            ]
            == "completed"
        )
        _wait_until(lambda: len([m for m in parent_received if "[LoopX Subagent Result]" in m]) == 2)
    finally:
        release_child.set()
        release_parent_busy.set()
        cleanup()


def test_async_subagent_cancel_and_restart_recovery_idempotent(tmp_path: Path) -> None:
    started = threading.Event()
    stopped = threading.Event()

    def handler(adapter: _FakeAdapter, message: str, _sink) -> dict[str, Any]:
        if "HANG" in message:
            started.set()
            adapter.interrupted.wait(timeout=10)
            stopped.set()
            return {"message": "STOPPED"}
        return {"message": f"ACK:{message[:30]}"}

    store, controller, base_url, cleanup = _make_harness(tmp_path, handler)
    try:
        parent = store.create_session(
            goal_id="goal-demo",
            agent_id="agy-cli",
            adapter_kind="oar_runtime",
            upstream_thread_id="parent-t",
            channel_id="goal.goal-demo",
            session_mode=CHAT_SESSION_MODE_MANAGED,
        )
        parent_id = parent["session_id"]

        # Cancel stops a running child cleanly.
        status, spawned = _http_json(
            base_url,
            "POST",
            f"/api/chat/sessions/{parent_id}/subagents",
            body={"role": "Long Runner", "prompt": "HANG", "workspace_path": str(tmp_path)},
            headers={"X-LoopX-Local-Owner": "1"},
        )
        assert status == 201
        child_id = spawned["child_session_id"]
        assert started.wait(timeout=5)

        cancel_status, cancelled = _http_json(
            base_url,
            "POST",
            f"/api/chat/sessions/{parent_id}/subagents/{child_id}/cancel",
            body={},
            headers={"X-LoopX-Local-Owner": "1"},
        )
        assert cancel_status == 200
        assert cancelled["subagent"]["status"] == "cancelled"
        assert stopped.wait(timeout=5)

        # Restart recovery: simulate a terminal child whose callback_state stayed "pending".
        orphan_child = store.create_session(
            session_id="orphan-child-1",
            goal_id="goal-demo",
            agent_id="codex",
            adapter_kind="codex_app_server",
            upstream_thread_id="orphan-thread",
            channel_id="subagent.orphan-child-1",
            session_mode=CHAT_SESSION_MODE_MANAGED,
            async_subagent={
                "schema_version": "loopx_async_subagent_meta_v0",
                "parent_session_id": parent_id,
                "parent_turn_id": None,
                "role": "Recovered Child",
                "depth": 1,
                "callback_mode": "auto_wake",
                "callback_state": "pending",
                "callback_reason": None,
                "callback_turn_id": None,
                "delivered_at": None,
                "workspace_path": str(tmp_path),
            },
        )
        orphan_turn, _ = store.create_queued_turn(
            orphan_child["session_id"],
            client_turn_id="subagent_start_orphan-child-1",
            message="do work",
            origin="subagent_spawn",
        )
        store.update_turn(
            orphan_child["session_id"],
            orphan_turn["turn_id"],
            expected_statuses={"queued"},
            status="completing",
            response={"message": "RECOVERED_SUMMARY"},
        )
        store.finalize_managed_turn_completion(orphan_child["session_id"], orphan_turn["turn_id"])

        assert recover_pending_async_subagent_callbacks(controller) == 1
        assert recover_pending_async_subagent_callbacks(controller) == 0
        recovered_meta = (store.load_session("orphan-child-1") or {})["async_subagent"]
        assert recovered_meta["callback_state"] == "delivered"
        assert recovered_meta["callback_turn_id"]

        # CLI loopback guard rejects non-loopback URLs.
        with pytest.raises(ValueError, match="loopback"):
            _validated_loopback_base_url("https://example.com")
        with pytest.raises(ValueError, match="loopback"):
            _validated_loopback_base_url("http://192.168.1.5:8767")
        assert _validated_loopback_base_url("http://127.0.0.1:8767/") == "http://127.0.0.1:8767"
    finally:
        cleanup()
