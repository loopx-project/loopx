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
    SUBAGENT_SECRET_FILENAME,
    SUBAGENT_TOKEN_HEADER,
    is_async_subagent_session,
    issue_subagent_capability_token,
    recover_pending_async_subagent_callbacks,
    settle_async_subagent_callback,
    verify_subagent_capability_token,
)
from loopx.chat.runtime import ChatRuntimeController
from loopx.chat.server import ChatHTTPServer, ChatRequestHandler
from loopx.chat.session_open import session_context
from loopx.chat.store import CHAT_SESSION_MODE_MANAGED, ChatSessionConflictError, ChatSessionStore
from loopx.cli_commands.subagent import _NoRedirectHandler, _validated_loopback_base_url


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


def _token_headers(
    store: ChatSessionStore,
    parent_session_id: str,
    *,
    goal_id: str | None = "goal-demo",
    workspace_root: Path,
    scope: str = "session",
    ttl_sec: int | None = None,
) -> dict[str, str]:
    token = issue_subagent_capability_token(
        store_root=store.root,
        parent_session_id=parent_session_id,
        goal_id=goal_id,
        workspace_root=workspace_root,
        scope=scope,  # type: ignore[arg-type]
        ttl_sec=ttl_sec,
    )
    return {SUBAGENT_TOKEN_HEADER: token}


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
        parent = store.update_session(parent["session_id"], manager_runtime_profile="trusted_owner")
        other_parent = store.create_session(
            goal_id="goal-demo",
            agent_id="agy-cli",
            adapter_kind="oar_runtime",
            upstream_thread_id="other-thread",
            channel_id="goal.goal-demo",
            session_mode=CHAT_SESSION_MODE_MANAGED,
        )
        other_parent = store.update_session(other_parent["session_id"], manager_runtime_profile="trusted_owner")
        parent_id = parent["session_id"]
        other_id = other_parent["session_id"]
        parent_headers = _token_headers(store, parent_id, workspace_root=tmp_path)
        other_headers = _token_headers(store, other_id, workspace_root=tmp_path)

        # Security (P1): missing token -> 403; forged static X-LoopX-Local-Owner: 1 -> 403; read_only: true -> 403.
        status, denied = _http_json(
            base_url,
            "POST",
            f"/api/chat/sessions/{parent_id}/subagents",
            body={"role": "Reviewer", "prompt": "SLOW_CHILD"},
        )
        assert status == 403
        assert denied["error_code"] == "subagent_capability_required"

        status, forged_denied = _http_json(
            base_url,
            "POST",
            f"/api/chat/sessions/{parent_id}/subagents",
            body={"role": "Reviewer", "prompt": "SLOW_CHILD"},
            headers={"X-LoopX-Local-Owner": "1"},
        )
        assert status == 403
        assert forged_denied["error_code"] == "subagent_capability_required"

        # Secret file created with strict 0600 permissions.
        secret_path = store.root / SUBAGENT_SECRET_FILENAME
        assert secret_path.is_file()
        assert (secret_path.stat().st_mode & 0o777) == 0o600

        # Cross-session token rejected.
        status, wrong_sid = _http_json(
            base_url,
            "POST",
            f"/api/chat/sessions/{parent_id}/subagents",
            body={"role": "Reviewer", "prompt": "SLOW_CHILD"},
            headers=other_headers,
        )
        assert status == 403
        assert wrong_sid["error_code"] == "capability_session_mismatch"

        # Tampered token rejected.
        raw_tok = parent_headers[SUBAGENT_TOKEN_HEADER]
        bad_tok = raw_tok[:-1] + ("A" if raw_tok[-1] != "A" else "B")
        status, bad_sig = _http_json(
            base_url,
            "POST",
            f"/api/chat/sessions/{parent_id}/subagents",
            body={"role": "Reviewer", "prompt": "SLOW_CHILD"},
            headers={SUBAGENT_TOKEN_HEADER: bad_tok},
        )
        assert status == 403
        assert bad_sig["error_code"] == "invalid_subagent_capability"

        # Goal mismatch token rejected.
        status, bad_goal = _http_json(
            base_url,
            "POST",
            f"/api/chat/sessions/{parent_id}/subagents",
            body={"role": "Reviewer", "prompt": "SLOW_CHILD"},
            headers=_token_headers(store, parent_id, goal_id="goal-other", workspace_root=tmp_path),
        )
        assert status == 403
        assert bad_goal["error_code"] == "capability_goal_mismatch"

        # Workspace containment: outside dir, sibling prefix dir, and symlink escape -> 403.
        outside_dir = tmp_path.parent / f"{tmp_path.name}_outside"
        outside_dir.mkdir(exist_ok=True)
        try:
            escape_link = tmp_path / "escape_link"
            escape_link.symlink_to(outside_dir)
            for escaped in (outside_dir, escape_link):
                ws_status, ws_denied = _http_json(
                    base_url,
                    "POST",
                    f"/api/chat/sessions/{parent_id}/subagents",
                    body={"role": "Escape", "prompt": "SLOW_CHILD", "workspace_path": str(escaped)},
                    headers=parent_headers,
                )
                assert ws_status == 403, (escaped, ws_status, ws_denied)
                assert ws_denied["error_code"] == "workspace_outside_parent"
        finally:
            outside_dir.rmdir() if outside_dir.exists() and not any(outside_dir.iterdir()) else None

        status, ro_denied = _http_json(
            base_url,
            "POST",
            f"/api/chat/sessions/{parent_id}/subagents",
            body={"role": "Reviewer", "prompt": "SLOW_CHILD", "read_only": True},
            headers=parent_headers,
        )
        assert status == 403
        assert ro_denied["error_code"] == "read_only_forbidden"

        # Spawn child — returns immediately while child is still blocked on release_child!
        allowed_subdir = tmp_path / "sub_ws"
        allowed_subdir.mkdir()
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
                "workspace_path": str(allowed_subdir),
            },
            headers=parent_headers,
        )
        elapsed = time.monotonic() - started_at
        assert status == 201
        assert elapsed < 2.0
        child_id = spawned["child_session_id"]
        assert child_started.wait(timeout=5)

        # Child's own token cannot spawn under or cancel parent!
        child_headers = _token_headers(store, child_id, workspace_root=allowed_subdir)
        st_child_spawn, child_spawn_denied = _http_json(
            base_url,
            "POST",
            f"/api/chat/sessions/{parent_id}/subagents",
            body={"role": "Hijack", "prompt": "SLOW_CHILD"},
            headers=child_headers,
        )
        assert st_child_spawn == 403
        assert child_spawn_denied["error_code"] == "capability_session_mismatch"
        st_child_cancel, child_cancel_denied = _http_json(
            base_url,
            "POST",
            f"/api/chat/sessions/{parent_id}/subagents/{child_id}/cancel",
            body={},
            headers=child_headers,
        )
        assert st_child_cancel == 403
        assert child_cancel_denied["error_code"] == "capability_session_mismatch"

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

        # Cross-parent isolation: GET returns 404; cancel with parent token on other parent returns 403,
        # and cancel with other parent's token on other parent returns 404.
        cross_status, _ = _http_json(
            base_url, "GET", f"/api/chat/sessions/{other_id}/subagents/{child_id}"
        )
        assert cross_status == 404
        cross_cancel, _ = _http_json(
            base_url,
            "POST",
            f"/api/chat/sessions/{other_id}/subagents/{child_id}/cancel",
            body={},
            headers=other_headers,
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
            headers=parent_headers,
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
        parent = store.update_session(parent["session_id"], manager_runtime_profile="trusted_owner")
        parent_id = parent["session_id"]
        parent_headers = _token_headers(store, parent_id, workspace_root=tmp_path)

        # Cancel stops a running child cleanly.
        status, spawned = _http_json(
            base_url,
            "POST",
            f"/api/chat/sessions/{parent_id}/subagents",
            body={"role": "Long Runner", "prompt": "HANG", "workspace_path": str(tmp_path)},
            headers=parent_headers,
        )
        assert status == 201
        child_id = spawned["child_session_id"]
        assert started.wait(timeout=5)

        # Forged static header cannot cancel.
        forged_cancel, forged_body = _http_json(
            base_url,
            "POST",
            f"/api/chat/sessions/{parent_id}/subagents/{child_id}/cancel",
            body={},
            headers={"X-LoopX-Local-Owner": "1"},
        )
        assert forged_cancel == 403
        assert forged_body["error_code"] == "subagent_capability_required"

        cancel_status, cancelled = _http_json(
            base_url,
            "POST",
            f"/api/chat/sessions/{parent_id}/subagents/{child_id}/cancel",
            body={},
            headers=parent_headers,
        )
        assert cancel_status == 200
        assert cancelled["subagent"]["status"] == "cancelled"
        assert stopped.wait(timeout=5)

        # Generic session.create and session.update must reject async_subagent (P2 #2).
        with pytest.raises(ValueError, match="internal async subagent spawn"):
            store.create_session(
                session_id="sneaky-sub",
                goal_id="goal-demo",
                agent_id="codex",
                adapter_kind="codex_app_server",
                upstream_thread_id="sneaky-thread",
                channel_id="subagent.sneaky-sub",
                async_subagent={
                    "schema_version": "loopx_async_subagent_meta_v0",
                    "parent_session_id": parent_id,
                    "parent_turn_id": None,
                    "role": "Sneaky",
                    "depth": 1,
                    "callback_mode": "auto_wake",
                    "callback_state": "pending",
                },
            )
        with pytest.raises(ValueError, match="unsupported chat session fields"):
            store.update_session(child_id, async_subagent={"role": "Tampered"})

        # Restart recovery: simulate a terminal child whose callback_state stayed "pending".
        orphan_child = store.create_async_subagent_session(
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
        assert orphan_turn["turn_id"] in recovered_meta["settled_callback_turn_ids"]
        assert recovered_meta["callback_revision"] >= 1

        # P2 #4 CAS: stale expected_callback_revision fails with ChatSessionConflictError.
        with pytest.raises(ChatSessionConflictError):
            store.update_async_subagent_callback(
                "orphan-child-1",
                expected_callback_state="delivered",
                expected_callback_revision=0,
                callback_summary="stale overwrite",
            )

        # P2 #4 multi-turn recovery: earlier terminal turn MUST recover even while a newer turn is still running.
        multi_child = store.create_async_subagent_session(
            session_id="multi-turn-child-1",
            goal_id="goal-demo",
            agent_id="codex",
            adapter_kind="codex_app_server",
            upstream_thread_id="multi-thread",
            channel_id="subagent.multi-turn-child-1",
            session_mode=CHAT_SESSION_MODE_MANAGED,
            async_subagent={
                "schema_version": "loopx_async_subagent_meta_v0",
                "parent_session_id": parent_id,
                "parent_turn_id": None,
                "role": "Multi-Turn Child",
                "depth": 1,
                "callback_mode": "auto_wake",
                "callback_state": "pending",
                "callback_reason": None,
                "callback_turn_id": None,
                "delivered_at": None,
                "workspace_path": str(tmp_path),
            },
        )
        t1, _ = store.create_queued_turn(
            multi_child["session_id"],
            client_turn_id="multi_t1",
            message="first",
            origin="subagent_spawn",
        )
        store.update_turn(
            multi_child["session_id"],
            t1["turn_id"],
            expected_statuses={"queued"},
            status="completing",
            response={"message": "FIRST_DONE"},
        )
        store.finalize_managed_turn_completion(multi_child["session_id"], t1["turn_id"])
        # Start a newer non-terminal turn (becomes latest turn!).
        t2, _ = store.create_queued_turn(
            multi_child["session_id"],
            client_turn_id="multi_t2",
            message="second",
            origin="subagent_spawn",
        )
        store.update_turn(
            multi_child["session_id"],
            t2["turn_id"],
            expected_statuses={"queued"},
            status="running",
        )
        store.update_session(multi_child["session_id"], active_turn_id=t2["turn_id"])
        assert recover_pending_async_subagent_callbacks(controller) == 1
        meta_after_t1 = (store.load_session("multi-turn-child-1") or {})["async_subagent"]
        assert meta_after_t1["settled_callback_turn_ids"] == [t1["turn_id"]]
        # Now finish t2 without direct callback -> recovery must also deliver t2!
        store.update_turn(
            multi_child["session_id"],
            t2["turn_id"],
            expected_statuses={"running"},
            status="completing",
            response={"message": "SECOND_DONE"},
        )
        store.finalize_managed_turn_completion(multi_child["session_id"], t2["turn_id"])
        assert recover_pending_async_subagent_callbacks(controller) == 1
        assert recover_pending_async_subagent_callbacks(controller) == 0
        meta_after_t2 = (store.load_session("multi-turn-child-1") or {})["async_subagent"]
        assert set(meta_after_t2["settled_callback_turn_ids"]) == {t1["turn_id"], t2["turn_id"]}

        # P1 #4: owner token (ws=None) for a parent with NO resolvable workspace fails closed with 403.
        no_ws_parent = store.create_session(
            goal_id="goal-unregistered-no-ws",
            agent_id="codex",
            adapter_kind="codex_app_server",
            upstream_thread_id="no-ws-thread",
            channel_id="goal.goal-unregistered-no-ws",
            session_mode=CHAT_SESSION_MODE_MANAGED,
        )
        no_ws_owner_token = issue_subagent_capability_token(
            store_root=store.root,
            parent_session_id=no_ws_parent["session_id"],
            goal_id=None,
            workspace_root=None,
            scope="owner",
        )
        st_no_ws, body_no_ws = _http_json(
            base_url,
            "POST",
            f"/api/chat/sessions/{no_ws_parent['session_id']}/subagents",
            body={"role": "No WS", "prompt": "SLOW_CHILD"},
            headers={SUBAGENT_TOKEN_HEADER: no_ws_owner_token},
        )
        assert st_no_ws == 403
        assert body_no_ws["error_code"] == "workspace_authorization_unavailable"

        # P1 #2: relative workspace metadata (".") and empty Goal repo both fail closed with 403 (never Path.cwd()).
        rel_ws_parent = store.create_async_subagent_session(
            session_id="rel-ws-parent",
            goal_id="goal-rel-ws",
            agent_id="codex",
            adapter_kind="codex_app_server",
            upstream_thread_id="rel-ws-thread",
            channel_id="subagent.rel-ws-parent",
            session_mode=CHAT_SESSION_MODE_MANAGED,
            async_subagent={
                "schema_version": "loopx_async_subagent_meta_v0",
                "parent_session_id": parent_id,
                "parent_turn_id": None,
                "role": "Rel WS",
                "depth": 1,
                "callback_mode": "auto_wake",
                "callback_state": "pending",
                "callback_reason": None,
                "callback_turn_id": None,
                "delivered_at": None,
                "workspace_path": "/tmp/placeholder-rel",
            },
        )
        # Mutate raw session.json to simulate legacy relative workspace_path "." on disk.
        rel_path = store._session_path(rel_ws_parent["session_id"])
        rel_doc = json.loads(rel_path.read_text("utf-8"))
        rel_doc["async_subagent"]["workspace_path"] = "."
        rel_path.write_text(json.dumps(rel_doc), encoding="utf-8")
        rel_owner_tok = issue_subagent_capability_token(
            store_root=store.root,
            parent_session_id=rel_ws_parent["session_id"],
            goal_id=None,
            workspace_root=None,
            scope="owner",
        )
        st_rel, body_rel = _http_json(
            base_url,
            "POST",
            f"/api/chat/sessions/{rel_ws_parent['session_id']}/subagents",
            body={"role": "Child", "prompt": "hi"},
            headers={SUBAGENT_TOKEN_HEADER: rel_owner_tok},
        )
        assert st_rel == 403
        assert body_rel["error_code"] == "workspace_authorization_unavailable"

        empty_repo_reg = tmp_path / "empty-repo-reg.json"
        empty_repo_reg.write_text(
            json.dumps(
                {
                    "common_runtime_root": str(tmp_path / "runtime"),
                    "goals": [
                        {
                            "id": "goal-empty-repo",
                            "domain": "engineering",
                            "status": "active",
                            "repo": "",
                            "state_file": "state.md",
                            "adapter": {"kind": "engineering", "status": "connected-read-only"},
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        orig_reg = controller.registry_path
        controller.registry_path = empty_repo_reg
        try:
            er_parent = store.create_session(
                goal_id="goal-empty-repo",
                agent_id="codex",
                adapter_kind="codex_app_server",
                upstream_thread_id="er-thread",
                channel_id="goal.goal-empty-repo",
                session_mode=CHAT_SESSION_MODE_MANAGED,
            )
            er_owner_tok = issue_subagent_capability_token(
                store_root=store.root,
                parent_session_id=er_parent["session_id"],
                goal_id=None,
                workspace_root=None,
                scope="owner",
            )
            st_er, body_er = _http_json(
                base_url,
                "POST",
                f"/api/chat/sessions/{er_parent['session_id']}/subagents",
                body={"role": "Child", "prompt": "hi"},
                headers={SUBAGENT_TOKEN_HEADER: er_owner_tok},
            )
            assert st_er == 403
            assert body_er["error_code"] == "workspace_authorization_unavailable"
        finally:
            controller.registry_path = orig_reg

        # P2 #1: atomic .async-subagent-secret publish leaves no leftover .tmp files.
        assert list(store.root.glob(f"{SUBAGENT_SECRET_FILENAME}.*.tmp")) == []

        # P1 #1: >4,000-char response containing NUL byte sanitizes, persists, and delivers cleanly.
        huge_child = store.create_async_subagent_session(
            session_id="huge-summary-child",
            goal_id="goal-demo",
            agent_id="codex",
            adapter_kind="codex_app_server",
            upstream_thread_id="huge-thread",
            channel_id="subagent.huge-summary-child",
            session_mode=CHAT_SESSION_MODE_MANAGED,
            async_subagent={
                "schema_version": "loopx_async_subagent_meta_v0",
                "parent_session_id": parent_id,
                "parent_turn_id": None,
                "role": "Verbose Child",
                "depth": 1,
                "callback_mode": "auto_wake",
                "callback_state": "pending",
                "callback_reason": None,
                "callback_turn_id": None,
                "delivered_at": None,
                "workspace_path": str(tmp_path),
            },
        )
        huge_turn, _ = store.create_queued_turn(
            huge_child["session_id"],
            client_turn_id="huge-t1",
            message="write essay",
            origin="subagent_spawn",
        )
        store.update_turn(
            huge_child["session_id"],
            huge_turn["turn_id"],
            expected_statuses={"queued"},
            status="completing",
            response={"message": ("A" * 2500) + "\x00" + ("B" * 2500)},
        )
        store.finalize_managed_turn_completion(huge_child["session_id"], huge_turn["turn_id"])
        huge_plan = settle_async_subagent_callback(controller, "huge-summary-child", huge_turn["turn_id"])
        assert huge_plan is not None and huge_plan["action"] == "deliver"
        huge_meta = (store.load_session("huge-summary-child") or {})["async_subagent"]
        assert huge_meta["callback_state"] == "delivered"
        assert "\x00" not in huge_meta["callback_summary"]
        assert len(huge_meta["callback_summary"]) <= 4000

        # P2 #3: >64 settled turns advance watermark and do NOT churn on recovery.
        churn_child = store.create_async_subagent_session(
            session_id="churn-child-1",
            goal_id="goal-demo",
            agent_id="codex",
            adapter_kind="codex_app_server",
            upstream_thread_id="churn-thread",
            channel_id="subagent.churn-child-1",
            session_mode=CHAT_SESSION_MODE_MANAGED,
            async_subagent={
                "schema_version": "loopx_async_subagent_meta_v0",
                "parent_session_id": parent_id,
                "parent_turn_id": None,
                "role": "High Turn Child",
                "depth": 1,
                "callback_mode": "auto_wake",
                "callback_state": "pending",
                "callback_reason": None,
                "callback_turn_id": None,
                "delivered_at": None,
                "workspace_path": str(tmp_path),
            },
        )
        for i in range(66):
            ti, _ = store.create_queued_turn(
                churn_child["session_id"],
                client_turn_id=f"churn-t-{i:03d}",
                message=f"step {i}",
                origin="subagent_spawn",
            )
            store.update_turn(
                churn_child["session_id"],
                ti["turn_id"],
                expected_statuses={"queued"},
                status="completing",
                response={"message": f"done {i}"},
            )
            store.finalize_managed_turn_completion(churn_child["session_id"], ti["turn_id"])
            res_i = settle_async_subagent_callback(controller, "churn-child-1", ti["turn_id"])
            assert res_i is not None and res_i["action"] == "deliver"
        churn_meta = (store.load_session("churn-child-1") or {})["async_subagent"]
        assert len(churn_meta["settled_callback_turn_ids"]) == 64
        assert isinstance(churn_meta.get("settled_callback_watermark"), str)
        assert recover_pending_async_subagent_callbacks(controller) == 0

        # P1 #3: mixed ISO precision and empty-timestamp turns handled strictly via chronology_key.
        from loopx.chat.async_subagent import _turn_is_already_settled

        wm_meta = {
            "callback_state": "delivered",
            "settled_callback_turn_ids": [],
            "settled_callback_watermark": "2026-12-26T10:00:00.500Z|turn-mid",
        }
        assert _turn_is_already_settled(wm_meta, "turn-whole", {"completed_at": "2026-12-26T10:00:00Z"}) is True
        assert _turn_is_already_settled(wm_meta, "turn-later-ms", {"completed_at": "2026-12-26T10:00:00.999Z"}) is False
        assert _turn_is_already_settled(wm_meta, "turn-later-us", {"completed_at": "2026-12-26T10:00:00.500100Z"}) is False
        assert _turn_is_already_settled(wm_meta, "turn-no-ts", {"completed_at": "", "last_activity_at": "", "created_at": ""}) is False
        assert _turn_is_already_settled(wm_meta, "turn-none", None) is False

        # CLI loopback guard rejects non-loopback URLs, paths, queries, fragments, @, and redirects.
        with pytest.raises(ValueError, match="loopback"):
            _validated_loopback_base_url("https://example.com")
        with pytest.raises(ValueError, match="loopback"):
            _validated_loopback_base_url("http://192.168.1.5:8767")
        with pytest.raises(ValueError, match="credentials"):
            _validated_loopback_base_url("http://user@127.0.0.1:8767")
        with pytest.raises(ValueError, match="bare loopback origin"):
            _validated_loopback_base_url("http://127.0.0.1:8767/extra")
        with pytest.raises(ValueError, match="bare loopback origin"):
            _validated_loopback_base_url("http://127.0.0.1:8767?x=1")
        with pytest.raises(ValueError, match="bare loopback origin"):
            _validated_loopback_base_url("http://127.0.0.1:8767#frag")
        with pytest.raises(ValueError, match="invalid port"):
            _validated_loopback_base_url("http://127.0.0.1:notaport")
        with pytest.raises(ValueError, match="Refusing HTTP redirect"):
            _NoRedirectHandler().redirect_request(None, None, 302, "Found", {}, "https://evil.example")
        assert _validated_loopback_base_url("http://127.0.0.1:8767/") == "http://127.0.0.1:8767"
    finally:
        cleanup()


def test_async_subagent_session_open_cold_start_model_env_and_security_regressions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Covers P0-1, P1-1, P1-2, P1-3, P1-4, P1-5, and P1-6."""
    from loopx.chat.oar_chat_adapter import OarChatAdapter

    # P0-1 + P1-1 + P1-3: direct _prepare_owned_adapter (no _start_adapter mock!)
    captured_oar_calls: list[dict[str, Any]] = []

    class _StubOarAdapter:
        def __init__(self, **kwargs: Any) -> None:
            captured_oar_calls.append(kwargs)
            self.upstream_thread_id = "real-native-thread-999"
            self.confirmed_native_id = "real-native-thread-999"
            self.current_model_id = kwargs.get("model")
            self.model_settings = {"agent_reasoning_effort": kwargs.get("reasoning_effort"), "agent_service_tier": None}

        def capabilities(self) -> dict[str, Any]:
            return {"adapter_kind": "oar_runtime"}

        def healthcheck(self) -> bool:
            return True

        def close_session(self) -> None:
            pass

    monkeypatch.setenv("OPENAI_API_KEY", "sk-secret-do-not-leak")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-secret")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/tmp/claude-cfg")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp-secret-do-not-leak")
    monkeypatch.setenv("SSH_AUTH_SOCK", "/tmp/ssh-agent.sock")
    monkeypatch.setenv("CUSTOM_TOOL_VAR", "keep-me")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.internal:8080")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1,localhost")
    monkeypatch.setenv("NODE_EXTRA_CA_CERTS", "/etc/ssl/corp-ca.pem")
    monkeypatch.setenv("OPENCODE_CUSTOM_FLAG", "enabled")
    monkeypatch.setenv("LOOPX_OAR_HOST_TOKEN", "oar-host-secret")
    monkeypatch.setenv("LOOPX_HUB_TOKEN", "hub-secret-do-not-leak")
    monkeypatch.setenv("LOOPX_WORKBENCH_SECRET", "wb-secret-do-not-leak")
    monkeypatch.setenv("LOOPX_SESSION_TOKEN", "loopx-secret-do-not-leak")
    monkeypatch.setenv("LOOPX_SUBAGENT_TOKEN", "poisoned-parent-token")
    monkeypatch.setattr(OarChatAdapter, "start", classmethod(lambda cls, **kw: _StubOarAdapter(**kw)))

    store = ChatSessionStore(tmp_path / "rt-open", compact_on_init=False, startup_maintenance=False)
    controller = ChatRuntimeController(store=store, codex_bin="codex")
    controller.local_chat_url = "http://127.0.0.1:19999"
    child = store.create_async_subagent_session(
        session_id="child-cold-1",
        goal_id="goal-demo",
        agent_id="agy-cli",
        adapter_kind="oar_runtime",
        upstream_thread_id="pending-child-cold-1",
        channel_id="subagent.child-cold-1",
        session_mode=CHAT_SESSION_MODE_MANAGED,
        requested_agent_model_id="gemini-pro",
        requested_agent_reasoning_effort="high",
        async_subagent={
            "schema_version": "loopx_async_subagent_meta_v0",
            "parent_session_id": "parent-1",
            "parent_turn_id": None,
            "role": "Cold Start Check",
            "depth": 1,
            "permission_mode": "unrestricted_explicit",
            "callback_mode": "auto_wake",
            "callback_state": "pending",
            "workspace_path": str(tmp_path),
            "requested_agent_id": "agy-cli",
        },
    )
    turn, _ = store.create_queued_turn(
        child["session_id"],
        client_turn_id="subagent_start_child-cold-1",
        message="hello",
        origin="subagent_spawn",
    )
    child = store.update_session(child["session_id"], active_turn_id=turn["turn_id"])
    controller._prepare_owned_adapter(
        child,
        work_dir=tmp_path,
        objective="Async subagent role: Cold Start Check",
        accepted_turn_id=turn["turn_id"],
    )
    assert len(captured_oar_calls) == 1
    call = captured_oar_calls[0]
    assert call["resume_thread_id"] is None  # P0-1: never resume pending-<id>
    assert call["model"] == "gemini-pro"  # P1-1: requested model preserved for agy-cli
    assert call["permission_mode"] == "unrestricted_explicit"  # P1-2: inherited ceiling
    env = call["client_environment"]
    sub_env = call["session_env"]
    assert env["LOOPX_CHAT_URL"] == "http://127.0.0.1:19999"
    assert env["LOOPX_PARENT_SESSION_ID"] == "child-cold-1"
    assert "LOOPX_SUBAGENT_TOKEN" not in env
    assert sub_env["LOOPX_SUBAGENT_TOKEN"] != "poisoned-parent-token"
    cap = verify_subagent_capability_token(
        store_root=store.root,
        token=sub_env["LOOPX_SUBAGENT_TOKEN"],
        expected_parent_session_id="child-cold-1",
    )
    assert cap.scope == "session"
    assert cap.workspace_root == tmp_path.resolve()
    assert env["HTTPS_PROXY"] == "http://proxy.internal:8080"
    assert env["NO_PROXY"] == "127.0.0.1,localhost"
    assert env["NODE_EXTRA_CA_CERTS"] == "/etc/ssl/corp-ca.pem"
    assert "OPENAI_API_KEY" not in env  # P1-3: agy-cli async subagent excludes unrelated credentials
    assert "ANTHROPIC_API_KEY" not in env
    assert "GITHUB_TOKEN" not in env
    assert "SSH_AUTH_SOCK" not in env
    assert "CUSTOM_TOOL_VAR" not in env
    assert "LOOPX_HUB_TOKEN" not in env
    persisted = store.load_session("child-cold-1")
    assert persisted is not None and persisted["upstream_thread_id"] == "real-native-thread-999"  # P0-1 writeback

    # P1 #1 regression: ordinary (non-subagent) managed agy-cli & claude-code sessions
    # keep full host env (including SSH_AUTH_SOCK and custom vars) plus chat coordinates.
    import loopx.chat.session_open as _session_open_mod

    monkeypatch.setattr(_session_open_mod, "require_managed_agent_session", lambda *_a, **_kw: None)
    ordinary_agy = store.create_session(
        session_id="ordinary-agy-1",
        goal_id="goal-demo",
        agent_id="agy-cli",
        adapter_kind="oar_runtime",
        upstream_thread_id="ordinary-agy-thread",
        channel_id="agent.ordinary-agy",
        managed_agent_id="ordinary-agy",
        managed_workspace_path=str(tmp_path),
        session_mode=CHAT_SESSION_MODE_MANAGED,
    )
    ordinary_turn, _ = store.create_queued_turn(
        ordinary_agy["session_id"],
        client_turn_id="ordinary-turn-1",
        message="hello ordinary",
        origin="user",
    )
    ordinary_agy = store.update_session(ordinary_agy["session_id"], active_turn_id=ordinary_turn["turn_id"])
    controller._prepare_owned_adapter(
        ordinary_agy,
        work_dir=tmp_path,
        objective="Goal: goal-demo",
        accepted_turn_id=ordinary_turn["turn_id"],
    )
    ordinary_agy_env = captured_oar_calls[-1]["client_environment"]
    assert ordinary_agy_env["SSH_AUTH_SOCK"] == "/tmp/ssh-agent.sock"
    assert ordinary_agy_env["CUSTOM_TOOL_VAR"] == "keep-me"
    assert ordinary_agy_env["LOOPX_CHAT_URL"] == "http://127.0.0.1:19999"
    assert ordinary_agy_env["LOOPX_PARENT_SESSION_ID"] == "ordinary-agy-1"
    assert "LOOPX_OAR_HOST_TOKEN" not in ordinary_agy_env

    controller._start_adapter(
        agent_id="claude-code",
        work_dir=tmp_path,
        goal_id="goal-demo",
        objective="Ordinary Claude check",
        managed_read_default=True,
        oar_permission_mode="unrestricted_explicit",
        session_id="ordinary-claude-1",
    )
    ordinary_claude_env = captured_oar_calls[-1]["client_environment"]
    ordinary_claude_sub_env = captured_oar_calls[-1]["session_env"]
    assert ordinary_claude_env["SSH_AUTH_SOCK"] == "/tmp/ssh-agent.sock"
    assert ordinary_claude_env["CUSTOM_TOOL_VAR"] == "keep-me"
    assert ordinary_claude_env["LOOPX_CHAT_URL"] == "http://127.0.0.1:19999"
    assert ordinary_claude_env["LOOPX_PARENT_SESSION_ID"] == "ordinary-claude-1"
    assert "LOOPX_OAR_HOST_TOKEN" not in ordinary_claude_env
    assert "LOOPX_SUBAGENT_TOKEN" not in ordinary_claude_env
    assert verify_subagent_capability_token(
        store_root=store.root,
        token=ordinary_claude_sub_env["LOOPX_SUBAGENT_TOKEN"],
        expected_parent_session_id="ordinary-claude-1",
    ).scope == "session"

    # When local_chat_url is unset: ordinary sessions keep client_environment=None,
    # while async subagent sessions still enforce the narrow allowlist.
    controller.local_chat_url = None
    controller._start_adapter(
        agent_id="agy-cli",
        work_dir=tmp_path,
        goal_id="goal-demo",
        objective="Ordinary no-url check",
        managed_read_default=True,
        oar_permission_mode="unrestricted_explicit",
        session_id="ordinary-agy-no-url",
    )
    assert captured_oar_calls[-1]["client_environment"] is None
    controller._start_adapter(
        agent_id="agy-cli",
        work_dir=tmp_path,
        goal_id="goal-demo",
        objective="Subagent no-url check",
        managed_read_default=True,
        oar_permission_mode="unrestricted_explicit",
        session_id="subagent-agy-no-url",
        is_async_subagent=True,
    )
    sub_no_url_env = captured_oar_calls[-1]["client_environment"]
    assert sub_no_url_env is not None
    assert "CUSTOM_TOOL_VAR" not in sub_no_url_env
    assert "SSH_AUTH_SOCK" not in sub_no_url_env
    assert "LOOPX_CHAT_URL" not in sub_no_url_env
    controller.local_chat_url = "http://127.0.0.1:19999"

    # Round 2 P1-1: claude-code async subagent retains Anthropic/Claude + proxy/CA, excludes unrelated secrets
    controller._start_adapter(
        agent_id="claude-code",
        work_dir=tmp_path,
        goal_id="goal-demo",
        objective="Claude check",
        managed_read_default=True,
        oar_permission_mode="unrestricted_explicit",
        session_id="claude-session-1",
        is_async_subagent=True,
    )
    claude_env = captured_oar_calls[-1]["client_environment"]
    claude_sub_env = captured_oar_calls[-1]["session_env"]
    assert claude_env["ANTHROPIC_API_KEY"] == "sk-ant-secret"
    assert claude_env["CLAUDE_CONFIG_DIR"] == "/tmp/claude-cfg"
    assert claude_env["HTTPS_PROXY"] == "http://proxy.internal:8080"
    assert claude_env["LOOPX_CHAT_URL"] == "http://127.0.0.1:19999"
    assert claude_env["LOOPX_PARENT_SESSION_ID"] == "claude-session-1"
    assert "OPENAI_API_KEY" not in claude_env
    assert "GITHUB_TOKEN" not in claude_env
    assert "CUSTOM_TOOL_VAR" not in claude_env
    assert "LOOPX_HUB_TOKEN" not in claude_env
    assert "LOOPX_SUBAGENT_TOKEN" not in claude_env
    assert verify_subagent_capability_token(
        store_root=store.root,
        token=claude_sub_env["LOOPX_SUBAGENT_TOKEN"],
        expected_parent_session_id="claude-session-1",
    ).scope == "session"

    # P2 #3: other / unknown OAR subagent runtimes (e.g. opencode, pi) fail closed to minimal safe base env.
    for unknown_agent in ("opencode", "pi"):
        controller._start_adapter(
            agent_id=unknown_agent,
            work_dir=tmp_path,
            goal_id="goal-demo",
            objective="Unknown runtime check",
            managed_read_default=True,
            oar_permission_mode="unrestricted_explicit",
            session_id=f"{unknown_agent}-session-1",
            is_async_subagent=True,
        )
        unk_env = captured_oar_calls[-1]["client_environment"]
        unk_sub_env = captured_oar_calls[-1]["session_env"]
        assert unk_env["HTTPS_PROXY"] == "http://proxy.internal:8080"
        assert unk_env["LOOPX_CHAT_URL"] == "http://127.0.0.1:19999"
        assert unk_env["LOOPX_PARENT_SESSION_ID"] == f"{unknown_agent}-session-1"
        assert "LOOPX_SUBAGENT_TOKEN" not in unk_env
        assert unk_sub_env["LOOPX_SUBAGENT_TOKEN"] != "poisoned-parent-token"
        assert "OPENCODE_CUSTOM_FLAG" not in unk_env
        assert "OPENAI_API_KEY" not in unk_env
        assert "ANTHROPIC_API_KEY" not in unk_env
        assert "GITHUB_TOKEN" not in unk_env
        assert "SSH_AUTH_SOCK" not in unk_env
        assert "CUSTOM_TOOL_VAR" not in unk_env
        assert "LOOPX_HUB_TOKEN" not in unk_env
        assert "LOOPX_WORKBENCH_SECRET" not in unk_env
        assert "LOOPX_SESSION_TOKEN" not in unk_env

    # Channel separation: _client_environment strips LOOPX_SUBAGENT_TOKEN unconditionally (even for non-None dicts);
    # OarChatAdapter delivers Core's minted token strictly via open_params["env"].
    from loopx.hosts.oar_client import OarSessionClient, _client_environment as _oar_client_env

    assert "LOOPX_SUBAGENT_TOKEN" not in _oar_client_env()
    assert "LOOPX_SUBAGENT_TOKEN" not in _oar_client_env({"PATH": "/bin", "LOOPX_SUBAGENT_TOKEN": "stale-tok"})
    assert "loopx_subagent_token" not in _oar_client_env({"PATH": "/bin", "loopx_subagent_token": "stale-lower"})

    captured_rpc_calls: list[tuple[str, dict[str, object]]] = []
    fake_client = object.__new__(OarSessionClient)
    fake_client.call = lambda method, params, **_kw: (captured_rpc_calls.append((method, params)) or {"session_key": "sk-1"})  # type: ignore[method-assign]
    fake_client.open_session(
        {"runtime_id": "agy-cli"},
        client_environment={"PATH": "/bin", "LOOPX_SUBAGENT_TOKEN": "stale-client"},
    )
    assert "LOOPX_SUBAGENT_TOKEN" not in captured_rpc_calls[-1][1]["clientEnvironment"]  # type: ignore[operator]
    fake_adapter = OarChatAdapter(
        runtime_id="agy-cli",
        display_name="AGY",
        work_dir=tmp_path,
        session_id="s-open-env",
        oar_client=fake_client,
        client_environment={"PATH": "/bin", "LOOPX_SUBAGENT_TOKEN": "stale-client"},
        session_env={"LOOPX_SUBAGENT_TOKEN": "minted-via-open-params-env"},
    )
    fake_adapter._ensure_oar_session()
    assert "LOOPX_SUBAGENT_TOKEN" not in captured_rpc_calls[-1][1]["clientEnvironment"]  # type: ignore[operator]
    assert captured_rpc_calls[-1][1]["env"]["LOOPX_SUBAGENT_TOKEN"] == "minted-via-open-params-env"  # type: ignore[index]

    monkeypatch.setattr(
        controller,
        "capabilities",
        lambda: [
            {
                "agent_id": "agy-cli",
                "adapter_kind": "oar_runtime",
                "source": "builtin_oar",
                "available": True,
                "managed_unrestricted_available": True,
                "read_only_enforced": False,
            }
        ],
    )
    monkeypatch.setattr(
        _session_open_mod,
        "prepare_managed_session_route",
        lambda _ctrl, *, goal_id, executor, workspace, managed_agent_id, channel_id, **_kw: {
            "goal_id": goal_id,
            "agent_id": executor,
            "managed_agent_id": managed_agent_id,
            "managed_workspace_path": str(workspace.resolve()),
            "goal_instance_id": "gi-fresh-1",
            "channel_id": channel_id,
            "session_mode": CHAT_SESSION_MODE_MANAGED,
        },
    )
    opened, resumed = controller.open_session(
        goal_id="goal-demo",
        agent_id="agy-cli",
        work_dir=tmp_path,
        objective="Fresh launch check",
        mode="new",
        channel_id="agent.fresh-parent",
        managed_agent_id="fresh-parent",
    )
    assert resumed is False
    fresh_env = captured_oar_calls[-1]["client_environment"]
    fresh_sub_env = captured_oar_calls[-1]["session_env"]
    assert fresh_env["LOOPX_PARENT_SESSION_ID"] == opened["session_id"]
    assert "LOOPX_SUBAGENT_TOKEN" not in fresh_env
    fresh_cap = verify_subagent_capability_token(
        store_root=store.root,
        token=fresh_sub_env["LOOPX_SUBAGENT_TOKEN"],
        expected_parent_session_id=opened["session_id"],
    )
    assert fresh_cap.scope == "session"
    assert fresh_cap.workspace_root == tmp_path.resolve()

    # P2 #4: repr(OarChatAdapter) must never leak client_environment or session_env secrets.
    adapter_instance = OarChatAdapter(
        runtime_id="agy-cli",
        display_name="AGY",
        work_dir=tmp_path,
        session_id="s-repr",
        client_environment={"OPENAI_API_KEY": "top-secret-client-key"},
        session_env={"LOOPX_SUBAGENT_TOKEN": "top-secret-repr-token"},
    )
    rendered = repr(adapter_instance)
    assert "top-secret-repr-token" not in rendered
    assert "top-secret-client-key" not in rendered
    assert "LOOPX_SUBAGENT_TOKEN" not in rendered
    controller.close()

    # P1-2 (read-only parent cannot escalate), P1-4 (no scripted), P1-5 (concurrency cap), P1-6 (invalid ID -> 400)
    hold = threading.Event()
    release = threading.Event()

    def slow_handler(_adapter: _FakeAdapter, _message: str, _sink) -> dict[str, Any]:
        hold.set()
        release.wait(timeout=10)
        return {"message": "done"}

    store2, controller2, base_url, cleanup = _make_harness(tmp_path / "http", slow_handler)
    try:
        ro_parent = store2.create_session(
            goal_id="goal-demo",
            agent_id="codex",
            adapter_kind="codex_app_server",
            upstream_thread_id="ro-thread",
            channel_id="goal.goal-demo",
            session_mode=CHAT_SESSION_MODE_MANAGED,
        )
        unrestricted_parent = store2.create_session(
            goal_id="goal-demo",
            agent_id="agy-cli",
            adapter_kind="oar_runtime",
            upstream_thread_id="rw-thread",
            channel_id="agent.rw",
            managed_agent_id="rw",
            managed_workspace_path=str(tmp_path),
            session_mode=CHAT_SESSION_MODE_MANAGED,
        )

        # P1-6: invalid / encoded session IDs return 400 invalid_id
        for bad_path in (
            "/api/chat/sessions/..%2Ffoo/subagents",
            "/api/chat/sessions/../subagents",
            "/api/chat/sessions/a%20b/subagents",
        ):
            st, body = _http_json(base_url, "GET", bad_path)
            assert st == 400, (bad_path, st, body)
            assert body["error_code"] == "invalid_id"

        # P1-4: scripted rejected with 400
        ro_headers = _token_headers(store2, ro_parent["session_id"], workspace_root=tmp_path)
        rw_headers = _token_headers(store2, unrestricted_parent["session_id"], workspace_root=tmp_path)
        st, body = _http_json(
            base_url,
            "POST",
            f"/api/chat/sessions/{unrestricted_parent['session_id']}/subagents",
            body={"role": "Bad", "prompt": "hi", "agent_id": "scripted", "workspace_path": str(tmp_path)},
            headers=rw_headers,
        )
        assert st == 400
        assert body["error_code"] == "unsupported_agent"

        # P1-2: read-only parent cannot spawn unrestricted OAR child
        st, body = _http_json(
            base_url,
            "POST",
            f"/api/chat/sessions/{ro_parent['session_id']}/subagents",
            body={"role": "Escalate", "prompt": "hi", "agent_id": "agy-cli", "workspace_path": str(tmp_path)},
            headers=ro_headers,
        )
        assert st == 403
        assert body["error_code"] == "permission_escalation_denied"

        # P1-5: concurrent spawn burst of 12 caps strictly at 8 created (4 x 429)
        results: list[int] = []
        results_lock = threading.Lock()
        barrier = threading.Barrier(12)

        def spawn_one(idx: int) -> None:
            barrier.wait()
            st_i, _ = _http_json(
                base_url,
                "POST",
                f"/api/chat/sessions/{unrestricted_parent['session_id']}/subagents",
                body={"role": f"Worker {idx}", "prompt": "WAIT", "workspace_path": str(tmp_path)},
                headers=rw_headers,
            )
            with results_lock:
                results.append(st_i)

        threads = [threading.Thread(target=spawn_one, args=(i,)) for i in range(12)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=15)
        assert results.count(201) == 8, results
        assert results.count(429) == 4, results
    finally:
        release.set()
        cleanup()


def test_async_subagent_get_list_readonly_and_session_context_reuse(tmp_path: Path) -> None:
    """P1 #2 (GET /subagents read-only without owner header) and P2 #1/#2 (session_context + helper)."""
    adapter_calls: list[tuple[str, str]] = []

    def handler(adapter: _FakeAdapter, message: str, _sink) -> dict[str, Any]:
        adapter_calls.append((adapter.session_id, message))
        return {"message": "WOKE_PARENT"}

    store, controller, base_url, cleanup = _make_harness(tmp_path, handler)
    try:
        # P2 #1/#2: shared typed helper and goal-less async subagent session_context.
        project_dir = tmp_path / "proj-ws"
        project_dir.mkdir()
        subagent_no_goal = {
            "session_id": "sub-no-goal",
            "goal_id": None,
            "channel_id": "subagent.sub-no-goal",
            "async_subagent": {
                "parent_session_id": "parent-proj",
                "role": "Project Reviewer",
                "workspace_path": str(project_dir),
            },
        }
        assert is_async_subagent_session(subagent_no_goal) is True
        assert is_async_subagent_session({"session_id": "plain"}) is False
        assert is_async_subagent_session(None) is False
        ctx = session_context(
            controller,
            subagent_no_goal,
            lambda gid: (_ for _ in ()).throw(AssertionError(f"should not call goal_context({gid!r})")),
        )
        assert ctx["project"] == project_dir.resolve()
        assert ctx["objective"] == "Async subagent role: Project Reviewer"
        assert ctx["title"] == "Project Reviewer"

        # Set up a registry with a real goal workspace & objective so P2 #1 wake path uses session_context.
        goal_ws = tmp_path / "goal-repo"
        goal_ws.mkdir()
        (goal_ws / "state.md").write_text(
            "# Real Goal Title\n\n## Objective\nReal goal objective from registry\n",
            encoding="utf-8",
        )
        registry_path = tmp_path / "registry.json"
        registry_path.write_text(
            json.dumps(
                {
                    "common_runtime_root": str(tmp_path / "runtime"),
                    "goals": [
                        {
                            "id": "goal-demo",
                            "domain": "engineering",
                            "status": "active",
                            "repo": str(goal_ws),
                            "state_file": "state.md",
                            "adapter": {"kind": "engineering", "status": "connected-read-only"},
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        controller.registry_path = registry_path

        parent = store.create_session(
            goal_id="goal-demo",
            agent_id="codex",
            adapter_kind="codex_app_server",
            upstream_thread_id="parent-ro-thread",
            channel_id="goal.goal-demo",
            session_mode=CHAT_SESSION_MODE_MANAGED,
        )
        parent_id = parent["session_id"]

        child = store.create_async_subagent_session(
            session_id="pending-cb-child",
            goal_id="goal-demo",
            agent_id="codex",
            adapter_kind="codex_app_server",
            upstream_thread_id="child-ro-thread",
            channel_id="subagent.pending-cb-child",
            session_mode=CHAT_SESSION_MODE_MANAGED,
            async_subagent={
                "schema_version": "loopx_async_subagent_meta_v0",
                "parent_session_id": parent_id,
                "parent_turn_id": None,
                "role": "Pending Callback Child",
                "depth": 1,
                "callback_mode": "auto_wake",
                "callback_state": "pending",
                "callback_reason": None,
                "callback_turn_id": None,
                "delivered_at": None,
                "workspace_path": str(goal_ws),
            },
        )
        child_turn, _ = store.create_queued_turn(
            child["session_id"],
            client_turn_id="subagent_start_pending-cb-child",
            message="work",
            origin="subagent_spawn",
        )
        store.update_turn(
            child["session_id"],
            child_turn["turn_id"],
            expected_statuses={"queued"},
            status="completing",
            response={"message": "FINISHED_PENDING"},
        )
        store.finalize_managed_turn_completion(child["session_id"], child_turn["turn_id"])

        # Capture the work_dir/objective passed to resume_session_queue when settling.
        wake_calls: list[tuple[str, Path, str]] = []
        orig_resume = controller.resume_session_queue

        def recording_resume(*, session_id: str, work_dir: Path, objective: str, **kw: Any):
            wake_calls.append((session_id, work_dir, objective))
            return orig_resume(session_id=session_id, work_dir=work_dir, objective=objective, **kw)

        controller.resume_session_queue = recording_resume  # type: ignore[method-assign]

        # P1 #2: GET WITHOUT token (or with forged X-LoopX-Local-Owner) is strictly read-only!
        st_ro, body_ro = _http_json(
            base_url,
            "GET",
            f"/api/chat/sessions/{parent_id}/subagents",
            headers={"X-LoopX-Local-Owner": "1"},
        )
        assert st_ro == 200
        assert body_ro["subagents"][0]["callback_state"] == "pending"
        assert (store.load_session("pending-cb-child") or {})["async_subagent"]["callback_state"] == "pending"
        parent_turns_dir = store._session_dir(parent_id) / "turns"
        assert not parent_turns_dir.exists() or list(parent_turns_dir.glob("*.json")) == []
        assert store.messages(parent_id) == []
        assert adapter_calls == []
        assert wake_calls == []

        # Wrong-session token on GET is rejected with 403 (does not settle or leak).
        st_wrong_get, body_wrong_get = _http_json(
            base_url,
            "GET",
            f"/api/chat/sessions/{parent_id}/subagents",
            headers=_token_headers(store, "other-session-xyz", workspace_root=goal_ws),
        )
        assert st_wrong_get == 403
        assert body_wrong_get["error_code"] == "capability_session_mismatch"

        # P1 #2: GET WITH valid parent-bound capability token settles cleanly and wakes parent via session_context!
        st_owner, body_owner = _http_json(
            base_url,
            "GET",
            f"/api/chat/sessions/{parent_id}/subagents",
            headers=_token_headers(store, parent_id, workspace_root=goal_ws),
        )
        assert st_owner == 200
        assert body_owner["subagents"][0]["callback_state"] == "delivered"
        _wait_until(lambda: any(sid == parent_id for sid, _ in adapter_calls))
        assert len(wake_calls) == 1
        assert wake_calls[0][0] == parent_id
        assert wake_calls[0][1] == goal_ws.resolve()
        assert wake_calls[0][2] == "Real goal objective from registry"
    finally:
        cleanup()


def test_async_subagent_redacts_capability_tokens_in_callback_messages_and_list(tmp_path: Path) -> None:
    """Real minted capability tokens echoed in child output must never persist or leak via GET /subagents."""
    minted: dict[str, str] = {}

    def handler(_adapter: _FakeAdapter, message: str, _sink) -> dict[str, Any]:
        if "ECHO_SESSION_RAW" in message:
            tok = minted["session"]
            return {"message": f"Debug dump: {tok} done"}
        if "ECHO_ENV_AND_HEADER" in message:
            tok = minted["owner"]
            return {
                "message": (
                    f"LOOPX_SUBAGENT_TOKEN={tok}\n"
                    f"X-LoopX-Subagent-Token: {tok}\n"
                    "Config: max_tokens = 4096 in docs/foo.md; use Bearer auth."
                )
            }
        if "ECHO_BOUNDARY" in message:
            tok = minted["session"]
            return {"message": ("A" * 3810) + " " + tok + " tail"}
        return {"message": "PARENT_OK"}

    store, controller, base_url, cleanup = _make_harness(tmp_path, handler)
    try:
        parent = store.create_session(
            goal_id="goal-demo",
            agent_id="agy-cli",
            adapter_kind="oar_runtime",
            upstream_thread_id="parent-redact-thread",
            channel_id="goal.goal-demo",
            session_mode=CHAT_SESSION_MODE_MANAGED,
        )
        parent = store.update_session(parent["session_id"], manager_runtime_profile="trusted_owner")
        parent_id = parent["session_id"]

        minted["session"] = issue_subagent_capability_token(
            store_root=store.root,
            parent_session_id=parent_id,
            goal_id="goal-demo",
            workspace_root=tmp_path,
            scope="session",
        )
        minted["owner"] = issue_subagent_capability_token(
            store_root=store.root,
            parent_session_id=parent_id,
            goal_id="goal-demo",
            workspace_root=tmp_path,
            scope="owner",
        )
        parent_headers = {SUBAGENT_TOKEN_HEADER: minted["session"]}

        spawned_ids: list[str] = []
        for role, prompt in (
            ("Raw Echo", "ECHO_SESSION_RAW"),
            ("Env Header Echo", "ECHO_ENV_AND_HEADER"),
            ("Boundary Echo", "ECHO_BOUNDARY"),
        ):
            st, body = _http_json(
                base_url,
                "POST",
                f"/api/chat/sessions/{parent_id}/subagents",
                body={"role": role, "prompt": prompt, "workspace_path": str(tmp_path)},
                headers=parent_headers,
            )
            assert st == 201, (st, body)
            spawned_ids.append(body["child_session_id"])

        for cid in spawned_ids:
            _wait_until(
                lambda cid=cid: (store.load_session(cid) or {}).get("async_subagent", {}).get("callback_state")
                == "delivered"
            )

        forbidden_parts: list[str] = []
        for tok in minted.values():
            payload_b64, sig_b64 = tok.split(".", 1)
            forbidden_parts.extend([tok, payload_b64[:24], sig_b64[:16]])

        # 1) Persisted callback_summary on every child session must be redacted.
        for cid in spawned_ids:
            cb_summary = str((store.load_session(cid) or {})["async_subagent"]["callback_summary"])
            for part in forbidden_parts:
                assert part not in cb_summary, (cid, part, cb_summary)
            assert "[REDACTED_SUBAGENT_TOKEN]" in cb_summary, (cid, cb_summary)
        # Ordinary prose/markdown on the env+header child stays intact.
        env_summary = str((store.load_session(spawned_ids[1]) or {})["async_subagent"]["callback_summary"])
        assert "Config: max_tokens = 4096 in docs/foo.md; use Bearer auth." in env_summary
        assert env_summary.count("[REDACTED_SUBAGENT_TOKEN]") == 2

        # 2) Parent session durable messages.jsonl (raw file + store API) must never contain any token part.
        parent_messages = store.messages(parent_id)
        cb_user_texts = [str(m.get("text") or "") for m in parent_messages if m.get("role") == "user"]
        assert len(cb_user_texts) == 3
        for text in cb_user_texts:
            for part in forbidden_parts:
                assert part not in text, (part, text)
        raw_messages_path = store._session_dir(parent_id) / "messages.jsonl"
        assert raw_messages_path.is_file()
        raw_jsonl = raw_messages_path.read_text(encoding="utf-8")
        for part in forbidden_parts:
            assert part not in raw_jsonl, part
        assert "[REDACTED_SUBAGENT_TOKEN]" in raw_jsonl

        # 3) Legacy unredacted callback_summary already on disk is redacted on GET /subagents AND overwritten on settle.
        legacy_child = store.create_async_subagent_session(
            session_id="legacy-unredacted-child",
            goal_id="goal-demo",
            agent_id="codex",
            adapter_kind="codex_app_server",
            upstream_thread_id="legacy-thread",
            channel_id="subagent.legacy-unredacted-child",
            session_mode=CHAT_SESSION_MODE_MANAGED,
            async_subagent={
                "schema_version": "loopx_async_subagent_meta_v0",
                "parent_session_id": parent_id,
                "parent_turn_id": None,
                "role": "Legacy Child",
                "depth": 1,
                "callback_mode": "auto_wake",
                "callback_state": "pending",
                "callback_reason": None,
                "callback_turn_id": None,
                "delivered_at": None,
                "workspace_path": str(tmp_path),
                "callback_summary": f"Legacy leak {minted['session']}",
            },
        )
        legacy_turn, _ = store.create_queued_turn(
            legacy_child["session_id"],
            client_turn_id="legacy-t1",
            message="legacy work",
            origin="subagent_spawn",
        )
        store.update_turn(
            legacy_child["session_id"],
            legacy_turn["turn_id"],
            expected_statuses={"queued"},
            status="completing",
            response={"message": f"Legacy leak {minted['session']}"},
        )
        store.finalize_managed_turn_completion(legacy_child["session_id"], legacy_turn["turn_id"])

        list_status, listed = _http_json(base_url, "GET", f"/api/chat/sessions/{parent_id}/subagents")
        assert list_status == 200
        for row in listed["subagents"]:
            preview = str(row.get("summary_preview") or "")
            for part in forbidden_parts:
                assert part not in preview, (row["child_session_id"], part, preview)
        legacy_row = next(r for r in listed["subagents"] if r["child_session_id"] == "legacy-unredacted-child")
        assert "[REDACTED_SUBAGENT_TOKEN]" in str(legacy_row["summary_preview"])

        settled = settle_async_subagent_callback(controller, "legacy-unredacted-child", legacy_turn["turn_id"])
        assert settled is not None and settled["action"] == "deliver"
        refreshed_legacy_summary = str(
            (store.load_session("legacy-unredacted-child") or {})["async_subagent"]["callback_summary"]
        )
        assert "[REDACTED_SUBAGENT_TOKEN]" in refreshed_legacy_summary
        for part in forbidden_parts:
            assert part not in refreshed_legacy_summary
        final_jsonl = raw_messages_path.read_text(encoding="utf-8")
        for part in forbidden_parts:
            assert part not in final_jsonl, part
    finally:
        cleanup()
