from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
import time
from types import SimpleNamespace
from typing import Any

import pytest

from loopx.capabilities.machine_configuration.builtins import (
    build_builtin_machine_configuration_registry,
)
from loopx.capabilities.machine_configuration.store import machine_configuration_store_path
from loopx.chat.ark_ma_chat_adapter import (
    ARK_MA_CHAT_ADAPTER_KIND,
    ARK_MA_CHAT_AGENT_ID,
    ArkMaChatAdapter,
    ArkMaShutdownDetachedError,
    ark_ma_chat_readiness,
    format_ark_ma_upstream_turn_id,
    parse_ark_ma_upstream_turn_id,
)
from loopx.chat_runtime import ChatRuntimeController
from loopx.chat_store import ChatSessionStore
from loopx.control_plane.turn_driver.ark_ma_http_transport import ArkMaHttpClient
from loopx.control_plane.turn_driver.ark_ma_machine_config import (
    ARK_MANAGED_AGENT_NAMESPACE,
    ARK_MANAGED_AGENT_SCHEMA,
    normalize_ark_managed_agent_configuration,
    resolve_ark_ma_agent_binding,
)
from loopx.control_plane.turn_driver.ark_ma_turn_host import build_ark_ma_turn_host_runner


class _FakeMultiAgentMaState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.created_sessions: list[dict[str, Any]] = []
        self.events_by_session: dict[str, list[dict[str, Any]]] = {}
        self.session_status: dict[str, str] = {}
        self.user_message_posts: int = 0
        self.interrupt_posts: int = 0
        self.tool_results_received: list[dict[str, Any]] = []
        self.hold_turn_until_release: bool = False
        self.turn_post_seen = threading.Event()
        self.release_turn = threading.Event()
        self.next_reply_text: str = "completed after restart"
        self.require_tool_on_turn: dict[str, Any] | None = None


def _start_fake_server(state: _FakeMultiAgentMaState) -> tuple[ThreadingHTTPServer, str]:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            parts = [part for part in path.split("/") if part]
            if len(parts) == 4 and parts[:3] == ["api", "v3", "sessions"]:
                sid = parts[3]
                with state.lock:
                    status = state.session_status.get(sid, "idle")
                self._send_json(200, {"id": sid, "status": status})
                return
            if len(parts) == 5 and parts[:3] == ["api", "v3", "sessions"] and parts[4] == "events":
                sid = parts[3]
                with state.lock:
                    events = list(state.events_by_session.get(sid, []))
                self._send_json(200, {"data": events, "has_more": False})
                return
            self._send_json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            path = self.path.split("?", 1)[0]
            parts = [part for part in path.split("/") if part]
            if parts == ["api", "v3", "sessions"]:
                with state.lock:
                    sid = f"sesn-test-{len(state.created_sessions) + 1}"
                    state.created_sessions.append({"id": sid, **body})
                    state.events_by_session[sid] = []
                    state.session_status[sid] = "idle"
                self._send_json(200, {"id": sid, "status": "idle"})
                return
            if len(parts) == 5 and parts[:3] == ["api", "v3", "sessions"] and parts[4] == "events":
                sid = parts[3]
                incoming = body.get("events") or []
                first = incoming[0] if incoming else {}
                ev_type = str(first.get("type") or "")
                if ev_type == "user.interrupt":
                    with state.lock:
                        state.interrupt_posts += 1
                    self._send_json(200, {"data": [{"id": "evt-int"}]})
                    return
                if ev_type == "user.tool_result":
                    with state.lock:
                        ev_list = state.events_by_session.setdefault(sid, [])
                        tr_id = f"evt-tr-{len(ev_list) + 1}"
                        stored_tr = {"id": tr_id, **first}
                        state.tool_results_received.append(stored_tr)
                        ev_list.append(stored_tr)
                        tool_out = ""
                        for block in first.get("content") or []:
                            if isinstance(block, dict):
                                tool_out += str(block.get("text") or "")
                        is_err = bool(first.get("is_error"))
                        reply = f"tool_result(is_error={is_err}): {tool_out}"
                        ev_list.append({
                            "id": f"evt-msg-{len(ev_list) + 1}",
                            "type": "agent.message",
                            "content": [{"type": "text", "text": reply}],
                        })
                        ev_list.append({
                            "id": f"evt-idle-{len(ev_list) + 1}",
                            "type": "session.status_idle",
                            "stop_reason": {"type": "end_turn"},
                        })
                        state.session_status[sid] = "idle"
                    self._send_json(200, {"data": [{"id": tr_id}]})
                    return
                if ev_type == "user.message":
                    with state.lock:
                        state.user_message_posts += 1
                        ev_list = state.events_by_session.setdefault(sid, [])
                        anchor_id = f"evt-user-{len(ev_list) + 1}"
                        ev_list.append({"id": anchor_id, "type": "user.message", "content": first.get("content")})
                        if state.hold_turn_until_release:
                            state.session_status[sid] = "running"
                            state.turn_post_seen.set()
                        elif state.require_tool_on_turn is not None:
                            tool_spec = dict(state.require_tool_on_turn)
                            state.require_tool_on_turn = None
                            tu_id = f"evt-tu-{len(ev_list) + 1}"
                            ev_list.append({
                                "id": tu_id,
                                "type": "agent.tool_use",
                                "name": tool_spec["name"],
                                "input": tool_spec["input"],
                            })
                            ev_list.append({
                                "id": f"evt-ra-{len(ev_list) + 1}",
                                "type": "session.status_idle",
                                "stop_reason": {"type": "requires_action", "event_ids": [tu_id]},
                            })
                            state.session_status[sid] = "idle"
                        else:
                            ev_list.append({
                                "id": f"evt-msg-{len(ev_list) + 1}",
                                "type": "agent.message",
                                "content": [{"type": "text", "text": state.next_reply_text}],
                            })
                            ev_list.append({
                                "id": f"evt-idle-{len(ev_list) + 1}",
                                "type": "session.status_idle",
                                "stop_reason": {"type": "end_turn"},
                            })
                            state.session_status[sid] = "idle"
                    self._send_json(200, {"data": [{"id": anchor_id}]})
                    return
            self._send_json(404, {"error": "not found"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, f"http://127.0.0.1:{port}/api/v3"


def test_ark_ma_machine_config_normalization_and_precedence(tmp_path: Path) -> None:
    registry = build_builtin_machine_configuration_registry()
    assert ARK_MANAGED_AGENT_NAMESPACE in registry.namespace_ids

    normalized = normalize_ark_managed_agent_configuration({
        "schema_version": ARK_MANAGED_AGENT_SCHEMA,
        "agent_bindings": {
            "worker-alpha": {
                "ark_agent_id": "agent-alpha-001",
                "environment_id": "env-alpha-001",
                "vault_ids": ["v1", "v1", "v2"],
                "read_only_tools": False,
            },
            "worker-beta": {
                "ark_agent_id": "agent-beta-002",
                "read_only_tools": True,
            },
        },
    })
    assert normalized["agent_bindings"]["worker-alpha"]["vault_ids"] == ["v1", "v2"]
    assert normalized["agent_bindings"]["worker-beta"]["read_only_tools"] is True

    with pytest.raises(ValueError, match="unsupported fields"):
        normalize_ark_managed_agent_configuration({
            "schema_version": ARK_MANAGED_AGENT_SCHEMA,
            "agent_bindings": {"worker-alpha": {"ark_agent_id": "agent-1", "extra": 1}},
        })

    runtime_root = tmp_path / "runtime"
    cfg_path = machine_configuration_store_path(runtime_root)
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(
        json.dumps({
            "schema_version": "loopx_machine_configuration_v0",
            "namespaces": {ARK_MANAGED_AGENT_NAMESPACE: normalized},
        }),
        encoding="utf-8",
    )

    env = {
        "LOOPX_ARK_MA_AGENT_ID": "agent-global-999",
        "LOOPX_ARK_MA_ENVIRONMENT_ID": "env-global-999",
        "LOOPX_ARK_MA_BASE_URL": "http://127.0.0.1:1/api/v3",
        "ARK_API_KEY": "test-key",
    }
    alpha = resolve_ark_ma_agent_binding(runtime_root, managed_agent_id="worker-alpha", environ=env)
    assert alpha.ark_agent_id == "agent-alpha-001"
    assert alpha.environment_id == "env-alpha-001"
    assert alpha.vault_ids == ("v1", "v2")
    assert alpha.read_only_tools is False
    assert alpha.source == "machine_configuration"

    beta = resolve_ark_ma_agent_binding(runtime_root, managed_agent_id="worker-beta", environ=env)
    assert beta.ark_agent_id == "agent-beta-002"
    assert beta.environment_id == "env-global-999"
    assert beta.read_only_tools is True

    fallback = resolve_ark_ma_agent_binding(runtime_root, managed_agent_id="worker-other", environ=env)
    assert fallback.ark_agent_id == "agent-global-999"
    assert fallback.source == "env_global"

    # Readiness succeeds with only per-agent machine bindings (no global LOOPX_ARK_MA_AGENT_ID).
    readiness = ark_ma_chat_readiness(
        environ={"LOOPX_ARK_MA_BASE_URL": "http://127.0.0.1:1/api/v3", "ARK_API_KEY": "test-key"},
        runtime_root=runtime_root,
    )
    assert readiness == {"available": True, "transport": "http"}

    # build_ark_ma_turn_host_runner also resolves per-agent binding when --ark-ma-agent-id is omitted.
    args = SimpleNamespace(
        agent_id="worker-beta",
        ark_ma_agent_id=None,
        ark_ma_environment_id=None,
        ark_ma_env=None,
        ark_ma_profile=None,
        ark_ma_base_url=None,
        ark_ma_vault_id=None,
        ark_ma_cli=None,
        timeout_seconds=30.0,
        goal_id=None,
    )
    runner = build_ark_ma_turn_host_runner(
        args,
        runtime_root=runtime_root,
        registry_path=tmp_path / "registry.json",
    )
    assert callable(runner)


def test_multi_agent_distinct_ark_ids_and_read_only_guardrail(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    state = _FakeMultiAgentMaState()
    server, base_url = _start_fake_server(state)
    try:
        runtime_root = tmp_path / "runtime"
        work_dir = tmp_path / "workspace"
        work_dir.mkdir()
        cfg_path = machine_configuration_store_path(runtime_root)
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(
            json.dumps({
                "schema_version": "loopx_machine_configuration_v0",
                "namespaces": {
                    ARK_MANAGED_AGENT_NAMESPACE: {
                        "schema_version": ARK_MANAGED_AGENT_SCHEMA,
                        "agent_bindings": {
                            "agent-eng": {
                                "ark_agent_id": "agent-eng-111",
                                "environment_id": "env-eng-111",
                                "read_only_tools": False,
                            },
                            "agent-ro": {
                                "ark_agent_id": "agent-ro-222",
                                "environment_id": "env-ro-222",
                                "read_only_tools": True,
                                "use_model_auth": False,
                            },
                        },
                    }
                },
            }),
            encoding="utf-8",
        )
        env = {
            "LOOPX_ARK_MA_BASE_URL": base_url,
            "ARK_API_KEY": "secret-test-key",
            "LOOPX_ARK_MA_MODEL_AUTH_HEADER": "X-User-Model-Header-Authorization",
            "LOOPX_ARK_MA_MODEL_AUTH_ENV": "BYOK_TOKEN",
            "BYOK_TOKEN": "byok-secret-value",
            "LOOPX_ARK_MA_SELF_HOSTED_TOOLS": "1",
        }
        adapter_eng = ArkMaChatAdapter.start(
            work_dir=work_dir,
            managed_agent_id="agent-eng",
            runtime_root=runtime_root,
            environ=env,
        )
        adapter_ro = ArkMaChatAdapter.start(
            work_dir=work_dir,
            managed_agent_id="agent-ro",
            runtime_root=runtime_root,
            environ=env,
        )
        assert adapter_eng.ark_agent_id == "agent-eng-111"
        assert adapter_ro.ark_agent_id == "agent-ro-222"
        assert adapter_ro.default_read_only_tools is True
        assert isinstance(adapter_eng.client, ArkMaHttpClient)
        assert isinstance(adapter_ro.client, ArkMaHttpClient)
        assert adapter_eng.client.model_auth_env == "BYOK_TOKEN"
        assert adapter_ro.client.model_auth_env is None
        assert [row["agent"]["id"] for row in state.created_sessions] == ["agent-eng-111", "agent-ro-222"]

        # Read-only agent must reject self-hosted write tool at runtime even on normal turn.
        state.require_tool_on_turn = {
            "name": "write",
            "input": {"path": "blocked.txt", "content": "should not write"},
        }
        resp = adapter_ro.start_turn("try writing", event_sink=None)
        assert "is_error=True" in resp["message"]
        assert not (work_dir / "blocked.txt").exists()
        assert state.tool_results_received[-1]["is_error"] is True
    finally:
        server.shutdown()
        server.server_close()


def test_ark_ma_detach_and_restart_reattach_adopted_upstream_and_requires_action(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _FakeMultiAgentMaState()
    server, base_url = _start_fake_server(state)
    try:
        monkeypatch.setenv("LOOPX_ARK_MA_BASE_URL", base_url)
        monkeypatch.setenv("LOOPX_ARK_MA_AGENT_ID", "agent-reattach-001")
        monkeypatch.setenv("ARK_API_KEY", "secret-test-key")
        monkeypatch.setenv("LOOPX_ARK_MA_SELF_HOSTED_TOOLS", "1")

        work_dir = tmp_path / "workspace"
        work_dir.mkdir()
        (work_dir / "note.txt").write_text("hello from workspace\n", encoding="utf-8")

        # 1. Verify upstream_turn_id format/parse roundtrip
        encoded = format_ark_ma_upstream_turn_id("sesn-1", "evt-anchor-1")
        assert parse_ark_ma_upstream_turn_id(encoded) == ("sesn-1", "evt-anchor-1")
        assert parse_ark_ma_upstream_turn_id("sesn-1:deadbeef") is None

        # 2. Verify detach_for_shutdown stops polling WITHOUT sending user.interrupt
        state.hold_turn_until_release = True
        adapter = ArkMaChatAdapter.start(
            work_dir=work_dir,
            client=ArkMaHttpClient(base_url=base_url, api_key_env="ARK_API_KEY", poll_interval_seconds=0.05),
            self_hosted_tools=True,
        )
        captured_anchors: list[str] = []
        outcome: dict[str, Any] = {}

        def _worker() -> None:
            try:
                adapter.start_turn(
                    "long running task",
                    event_sink=lambda kind, payload: (
                        captured_anchors.append(str(payload["upstream_turn_id"]))
                        if kind == "turn.started" and payload.get("upstream_turn_id")
                        else None
                    ),
                )
            except BaseException as exc:  # noqa: BLE001
                outcome["exc"] = exc

        t = threading.Thread(target=_worker, daemon=True)
        t.start()
        assert state.turn_post_seen.wait(timeout=5.0)
        # Wait briefly for anchor callback to fire
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline and not any(a.startswith("arkma:") for a in captured_anchors):
            time.sleep(0.02)
        adapter.detach_for_shutdown()
        t.join(timeout=5.0)
        assert isinstance(outcome.get("exc"), ArkMaShutdownDetachedError)
        assert state.interrupt_posts == 0
        assert state.user_message_posts == 1
        persisted_upstream_turn_id = [a for a in captured_anchors if a.startswith("arkma:")][-1]
        upstream_sid, anchor_id = parse_ark_ma_upstream_turn_id(persisted_upstream_turn_id) or ("", "")
        assert upstream_sid == adapter.session_id
        assert anchor_id.startswith("evt-user-")

        # 3. Cloud completes while Core is restarted -> recover_exited_turn adopts with 0 duplicate POSTs!
        with state.lock:
            ev_list = state.events_by_session[upstream_sid]
            ev_list.append({
                "id": "evt-cloud-done-1",
                "type": "agent.message",
                "content": [{"type": "text", "text": "adopted answer without duplicate run"}],
            })
            ev_list.append({
                "id": "evt-cloud-idle-1",
                "type": "session.status_idle",
                "stop_reason": {"type": "end_turn"},
            })
            state.session_status[upstream_sid] = "idle"

        runtime_root = tmp_path / "loopx-runtime"
        store = ChatSessionStore(runtime_root / "chat")
        session = store.create_session(
            goal_id="goal-reattach",
            managed_agent_id="worker-1",
            managed_workspace_path=str(work_dir),
            agent_id=ARK_MA_CHAT_AGENT_ID,
            executor_endpoint_id=ARK_MA_CHAT_AGENT_ID,
            adapter_kind=ARK_MA_CHAT_ADAPTER_KIND,
            upstream_thread_id=upstream_sid,
            upstream_mode="default",
            channel_id="agent.worker-1",
        )
        turn, _ = store.create_turn(
            session["session_id"],
            client_turn_id="client-turn-reattach-1",
            message="long running task",
            origin="web",
        )
        store.update_turn(
            session["session_id"],
            turn["turn_id"],
            expected_statuses={"queued"},
            status="running",
            upstream_turn_id=persisted_upstream_turn_id,
        )
        # Simulate dead previous Core PID holding execution lock
        lock_path = store.turn_execution_lock_path(session["session_id"], turn["turn_id"])
        from loopx.file_lock import (
            _lock_id,
            lock_holder_host_label,
            lock_holder_machine_id,
            lock_holder_path,
        )

        holder_path = lock_holder_path(lock_path)
        holder_path.parent.mkdir(parents=True, exist_ok=True)
        holder_record: dict[str, Any] = {
            "schema_version": "loopx_file_lock_holder_v1",
            "pid": 99999999,
            "host": lock_holder_host_label(),
            "lock_id": _lock_id(lock_path),
            "agent_id": "loopx-chat",
            "operation": "execute_chat_turn",
            "policy": "single_flight",
            "acquired_at": "2026-12-12T00:00:00Z",
        }
        mid = lock_holder_machine_id()
        if mid is not None:
            holder_record["machine_id"] = mid
        holder_path.write_text(json.dumps(holder_record), encoding="utf-8")

        controller = ChatRuntimeController(store=store, codex_bin="codex")
        try:
            controller.recover_exited_turn(session["session_id"], turn["turn_id"])
            wait_deadline = time.monotonic() + 8.0
            final_turn = None
            while time.monotonic() < wait_deadline:
                final_turn = store.load_turn(session["session_id"], turn["turn_id"])
                if final_turn and final_turn.get("status") in {"completed", "failed", "timed_out"}:
                    break
                time.sleep(0.05)
            assert final_turn is not None
            assert final_turn["status"] == "completed", final_turn
            assert final_turn["response"]["message"] == "adopted answer without duplicate run"
            assert state.user_message_posts == 1  # ZERO duplicate user.message POSTs!
            final_session = store.load_session(session["session_id"])
            assert final_session is not None and final_session["active_turn_id"] is None
        finally:
            controller.close()

        # 4. Scenario B: Cloud paused on requires_action (read note.txt) across restart -> resumes tool & completes!
        state.hold_turn_until_release = False
        sid2 = "sesn-reattach-tool"
        with state.lock:
            state.events_by_session[sid2] = [
                {"id": "evt-u-2", "type": "user.message", "content": [{"type": "text", "text": "read note"}]},
                {"id": "evt-tu-2", "type": "agent.tool_use", "name": "read", "input": {"path": "note.txt"}},
                {
                    "id": "evt-ra-2",
                    "type": "session.status_idle",
                    "stop_reason": {"type": "requires_action", "event_ids": ["evt-tu-2"]},
                },
            ]
            state.session_status[sid2] = "idle"

        adapter2 = ArkMaChatAdapter.start(
            work_dir=work_dir,
            resume_thread_id=sid2,
            client=ArkMaHttpClient(base_url=base_url, api_key_env="ARK_API_KEY", poll_interval_seconds=0.05),
            self_hosted_tools=True,
        )
        reattached_resp = adapter2.reattach_turn(anchor_event_id="evt-u-2")
        assert "is_error=False" in reattached_resp["message"]
        assert "hello from workspace" in reattached_resp["message"]
    finally:
        server.shutdown()
        server.server_close()


def test_ark_ma_reattach_fail_closed_without_anchor_and_skips_already_submitted_tool(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = _FakeMultiAgentMaState()
    server, base_url = _start_fake_server(state)
    try:
        monkeypatch.setenv("LOOPX_ARK_MA_BASE_URL", base_url)
        monkeypatch.setenv("LOOPX_ARK_MA_AGENT_ID", "agent-reattach-002")
        monkeypatch.setenv("ARK_API_KEY", "secret-test-key")
        monkeypatch.setenv("LOOPX_ARK_MA_SELF_HOSTED_TOOLS", "1")

        work_dir = tmp_path / "workspace"
        work_dir.mkdir()
        runtime_root = tmp_path / "loopx-runtime"
        store = ChatSessionStore(runtime_root / "chat")
        session = store.create_session(
            goal_id="goal-fail-closed",
            managed_agent_id="worker-fc",
            managed_workspace_path=str(work_dir),
            agent_id=ARK_MA_CHAT_AGENT_ID,
            executor_endpoint_id=ARK_MA_CHAT_AGENT_ID,
            adapter_kind=ARK_MA_CHAT_ADAPTER_KIND,
            upstream_thread_id="sesn-fc-1",
            upstream_mode="default",
            channel_id="agent.worker-fc",
        )
        turn, _ = store.create_turn(
            session["session_id"],
            client_turn_id="client-turn-no-anchor",
            message="before post",
            origin="web",
        )
        store.update_turn(
            session["session_id"],
            turn["turn_id"],
            expected_statuses={"queued"},
            status="running",
            upstream_turn_id="sesn-fc-1:deadbeef",
        )
        lock_path = store.turn_execution_lock_path(session["session_id"], turn["turn_id"])
        from loopx.file_lock import (
            _lock_id,
            lock_holder_host_label,
            lock_holder_machine_id,
            lock_holder_path,
        )

        holder_path = lock_holder_path(lock_path)
        holder_path.parent.mkdir(parents=True, exist_ok=True)
        rec: dict[str, Any] = {
            "schema_version": "loopx_file_lock_holder_v1",
            "pid": 99999998,
            "host": lock_holder_host_label(),
            "lock_id": _lock_id(lock_path),
            "agent_id": "loopx-chat",
            "operation": "execute_chat_turn",
            "policy": "single_flight",
            "acquired_at": "2026-12-12T00:00:00Z",
        }
        mid = lock_holder_machine_id()
        if mid is not None:
            rec["machine_id"] = mid
        holder_path.write_text(json.dumps(rec), encoding="utf-8")

        controller = ChatRuntimeController(store=store, codex_bin="codex")
        try:
            controller.recover_exited_turn(session["session_id"], turn["turn_id"])
            failed = store.load_turn(session["session_id"], turn["turn_id"])
            assert failed is not None
            assert failed["status"] == "failed"
            assert failed["error_code"] == "server_restarted"
        finally:
            controller.close()

        # Reattach from earlier user.message when tool_use_1 already had user.tool_result submitted:
        # must NOT re-execute tool_use_1 and must adopt the final assistant message!
        sid = "sesn-dedup-tool"
        with state.lock:
            state.events_by_session[sid] = [
                {"id": "evt-u-1", "type": "user.message", "content": [{"type": "text", "text": "check"}]},
                {"id": "evt-tu-1", "type": "agent.tool_use", "name": "write", "input": {"path": "x.txt", "content": "dup"}},
                {
                    "id": "evt-ra-1",
                    "type": "session.status_idle",
                    "stop_reason": {"type": "requires_action", "event_ids": ["evt-tu-1"]},
                },
                {
                    "id": "evt-tr-1",
                    "type": "user.tool_result",
                    "tool_use_id": "evt-tu-1",
                    "content": [{"type": "text", "text": "already ran"}],
                    "is_error": False,
                },
                {
                    "id": "evt-msg-final",
                    "type": "agent.message",
                    "content": [{"type": "text", "text": "final after prior tool"}],
                },
                {
                    "id": "evt-idle-final",
                    "type": "session.status_idle",
                    "stop_reason": {"type": "end_turn"},
                },
            ]
            state.session_status[sid] = "idle"

        adapter = ArkMaChatAdapter.start(
            work_dir=work_dir,
            resume_thread_id=sid,
            client=ArkMaHttpClient(base_url=base_url, api_key_env="ARK_API_KEY", poll_interval_seconds=0.05),
            self_hosted_tools=True,
        )
        resp = adapter.reattach_turn(anchor_event_id="evt-u-1")
        assert resp["message"] == "final after prior tool"
        assert not (work_dir / "x.txt").exists()
        assert state.tool_results_received == []
    finally:
        server.shutdown()
        server.server_close()


def test_ark_ma_preamble_before_tool_round_does_not_cause_premature_idle_exit(
    tmp_path: Path,
) -> None:
    """Regression: a preamble agent.message in round 1 must not trigger early exit when
    GET /sessions reports idle before round 2's final agent.message arrives."""
    work_dir = tmp_path / "workspace"
    work_dir.mkdir()
    (work_dir / "data.txt").write_text("ok-value\n", encoding="utf-8")

    post_tr_polls = {"count": 0}
    events_store: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def _send(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path.endswith("/events"):
                if any(ev.get("type") == "user.tool_result" for ev in events_store):
                    post_tr_polls["count"] += 1
                    # Delay final answer until the 3rd poll after user.tool_result while session reports idle!
                    if post_tr_polls["count"] == 3:
                        events_store.append({
                            "id": "evt-final-msg",
                            "type": "agent.message",
                            "content": [{"type": "text", "text": "FINAL_VERIFIED_ANSWER"}],
                        })
                        events_store.append({
                            "id": "evt-final-idle",
                            "type": "session.status_idle",
                            "stop_reason": {"type": "end_turn"},
                        })
                self._send(200, {"data": list(events_store), "has_more": False})
                return
            self._send(200, {"id": "sesn-preamble", "status": "idle"})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            ev = (body.get("events") or [{}])[0]
            if ev.get("type") == "user.message":
                events_store.extend([
                    {"id": "evt-u-1", "type": "user.message", "content": ev.get("content")},
                    {"id": "evt-preamble-1", "type": "agent.message", "content": [{"type": "text", "text": "Reading file..."}]},
                    {"id": "evt-tu-1", "type": "agent.tool_use", "name": "read", "input": {"path": "data.txt"}},
                    {
                        "id": "evt-ra-1",
                        "type": "session.status_idle",
                        "stop_reason": {"type": "requires_action", "event_ids": ["evt-tu-1"]},
                    },
                ])
                self._send(200, {"data": [{"id": "evt-u-1"}]})
                return
            if ev.get("type") == "user.tool_result":
                events_store.append({"id": "evt-tr-1", **ev})
                self._send(200, {"data": [{"id": "evt-tr-1"}]})
                return
            self._send(200, {"data": []})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        client = ArkMaHttpClient(
            base_url=f"http://127.0.0.1:{port}/api/v3",
            api_key_env="ARK_API_KEY",
            poll_interval_seconds=0.05,
            environ={"ARK_API_KEY": "test-key"},
        )
        adapter = ArkMaChatAdapter.start(
            work_dir=work_dir,
            resume_thread_id="sesn-preamble",
            ark_agent_id="agent-preamble-test",
            client=client,
            self_hosted_tools=True,
            environ={"ARK_API_KEY": "test-key"},
        )
        resp = adapter.start_turn("inspect data", event_sink=None)
        assert "FINAL_VERIFIED_ANSWER" in resp["message"]
        assert post_tr_polls["count"] >= 3
    finally:
        server.shutdown()
        server.server_close()


def test_ark_ma_idle_catchup_executes_requires_action_after_round0_preamble(
    tmp_path: Path,
) -> None:
    """Regression: when poll 1 sees a round-0 preamble agent.message and GET /sessions
    immediately observes status=idle due to requires_action landing between /events and
    /sessions, the client must re-poll /events and execute the tool instead of exiting early."""
    work_dir = tmp_path / "workspace"
    work_dir.mkdir()
    (work_dir / "target.txt").write_text("caught-after-idle\n", encoding="utf-8")

    events_store: list[dict[str, Any]] = []
    phase = {"events_polls": 0, "tool_executed": False}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def _send(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path.endswith("/events"):
                if any(ev.get("type") == "user.message" for ev in events_store):
                    phase["events_polls"] += 1
                    # Poll 1: only preamble agent.message is visible yet (no tool_use yet!)
                    # Poll 2 (post-idle catch-up): tool_use + requires_action have landed!
                    if phase["events_polls"] == 2:
                        events_store.extend([
                            {"id": "evt-tu-r0", "type": "agent.tool_use", "name": "read", "input": {"path": "target.txt"}},
                            {
                                "id": "evt-ra-r0",
                                "type": "session.status_idle",
                                "stop_reason": {"type": "requires_action", "event_ids": ["evt-tu-r0"]},
                            },
                        ])
                self._send(200, {"data": list(events_store), "has_more": False})
                return
            # Session already transitioned to idle(requires_action) right after poll 1!
            self._send(200, {"id": "sesn-r0-race", "status": "idle"})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            ev = (body.get("events") or [{}])[0]
            if ev.get("type") == "user.message":
                events_store.extend([
                    {"id": "evt-u-r0", "type": "user.message", "content": ev.get("content")},
                    {"id": "evt-pre-r0", "type": "agent.message", "content": [{"type": "text", "text": "Starting read..."}]},
                ])
                self._send(200, {"data": [{"id": "evt-u-r0"}]})
                return
            if ev.get("type") == "user.tool_result":
                phase["tool_executed"] = True
                txt = "".join(b.get("text", "") for b in (ev.get("content") or []) if isinstance(b, dict))
                events_store.extend([
                    {"id": "evt-tr-r0", **ev},
                    {"id": "evt-final-r0", "type": "agent.message", "content": [{"type": "text", "text": f"DONE:{txt.strip()}"}]},
                    {"id": "evt-idle-r0", "type": "session.status_idle", "stop_reason": {"type": "end_turn"}},
                ])
                self._send(200, {"data": [{"id": "evt-tr-r0"}]})
                return
            self._send(200, {"data": []})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        client = ArkMaHttpClient(
            base_url=f"http://127.0.0.1:{port}/api/v3",
            api_key_env="ARK_API_KEY",
            poll_interval_seconds=0.05,
            environ={"ARK_API_KEY": "test-key"},
        )
        adapter = ArkMaChatAdapter.start(
            work_dir=work_dir,
            resume_thread_id="sesn-r0-race",
            ark_agent_id="agent-r0-race",
            client=client,
            self_hosted_tools=True,
            environ={"ARK_API_KEY": "test-key"},
        )
        resp = adapter.start_turn("read target", event_sink=None)
        assert phase["tool_executed"] is True
        assert "DONE:" in resp["message"]
        assert "caught-after-idle" in resp["message"]
    finally:
        server.shutdown()
        server.server_close()


def test_startup_sweep_reattaches_only_active_ark_ma_sessions(tmp_path: Path) -> None:
    from loopx.chat.ark_ma_reattach import (
        recover_active_ark_ma_sessions_on_startup as _recover_active_ark_ma_sessions_on_startup,
    )

    store = ChatSessionStore(tmp_path / "chat")
    ark_active = store.create_session(
        goal_id="g1",
        managed_agent_id="worker-1",
        managed_workspace_path=str(tmp_path),
        agent_id=ARK_MA_CHAT_AGENT_ID,
        executor_endpoint_id=ARK_MA_CHAT_AGENT_ID,
        adapter_kind=ARK_MA_CHAT_ADAPTER_KIND,
        upstream_thread_id="sesn-sweep-1",
        upstream_mode="default",
        channel_id="agent.worker-1",
    )
    turn, _ = store.create_turn(ark_active["session_id"], client_turn_id="c-sweep", message="hi", origin="web")
    store.update_session(ark_active["session_id"], status="busy", active_turn_id=turn["turn_id"])

    # Idle Ark MA session should not be touched
    store.create_session(
        goal_id="g1",
        managed_agent_id="worker-2",
        managed_workspace_path=str(tmp_path),
        agent_id=ARK_MA_CHAT_AGENT_ID,
        executor_endpoint_id=ARK_MA_CHAT_AGENT_ID,
        adapter_kind=ARK_MA_CHAT_ADAPTER_KIND,
        upstream_thread_id="sesn-sweep-2",
        upstream_mode="default",
        channel_id="agent.worker-2",
    )

    called: list[tuple[str, str]] = []

    class _StubController:
        def recover_exited_turn(self, session_id: str, turn_id: str | None = None) -> None:
            called.append((session_id, str(turn_id or "")))

    recovered = _recover_active_ark_ma_sessions_on_startup(store, _StubController())  # type: ignore[arg-type]
    assert recovered == [ark_active["session_id"]]
    assert called == [(ark_active["session_id"], turn["turn_id"])]


def test_agent_onboard_surfaces_public_safe_ark_ma_binding_readback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.agent_onboarding import build_agent_onboarding_packet

    project = tmp_path / "proj"
    project.mkdir()
    runtime_root = tmp_path / "runtime"
    cfg_path = machine_configuration_store_path(runtime_root)
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(
        json.dumps({
            "schema_version": "loopx_machine_configuration_v0",
            "namespaces": {
                ARK_MANAGED_AGENT_NAMESPACE: {
                    "schema_version": ARK_MANAGED_AGENT_SCHEMA,
                    "agent_bindings": {
                        "peer-ro": {
                            "ark_agent_id": "agent-secret-id-999",
                            "environment_id": "env-secret-id-888",
                            "vault_ids": ["v-1"],
                            "read_only_tools": True,
                            "use_model_auth": False,
                        }
                    },
                }
            },
        }),
        encoding="utf-8",
    )
    monkeypatch.setenv("LOOPX_ARK_MA_BASE_URL", "http://127.0.0.1:1/api/v3")
    monkeypatch.setenv("ARK_API_KEY", "test-key")
    monkeypatch.delenv("LOOPX_ARK_MA_AGENT_ID", raising=False)

    packet = build_agent_onboarding_packet(
        project=project,
        agent_type="ark-managed-agent",
        goal_id="sample-goal",
        agent_id="peer-ro",
        runtime_root_arg=str(runtime_root),
    )
    readback = packet["ark_managed_agent_binding"]
    assert readback["schema_version"] == "loopx_ark_ma_onboarding_binding_v0"
    assert readback["configured"] is True
    assert readback["binding_source"] == "machine_configuration"
    assert readback["has_environment_override"] is True
    assert readback["vault_count"] == 1
    assert readback["read_only_tools"] is True
    assert readback["read_only_bash_prefix_count"] == 0
    assert readback["use_model_auth"] is False
    assert readback["transport_available"] is True
    assert readback["transport"] == "http"
    # Raw private IDs must never leak into the onboarding readback packet
    serialized = json.dumps(readback)
    assert "agent-secret-id-999" not in serialized
    assert "env-secret-id-888" not in serialized


def test_steward_turn_execution_prefers_adapter_ark_agent_id_over_global_env() -> None:
    """Regression: native_loopx turns on a per-agent bound ArkMaChatAdapter must pass
    adapter.ark_agent_id / adapter.environment_id rather than falling back to the global env."""
    source = (
        Path(__file__).resolve().parents[1]
        / "loopx"
        / "capabilities"
        / "native_chat"
        / "steward_turn_execution.py"
    ).read_text(encoding="utf-8")
    assert "isinstance(adapter, ArkMaChatAdapter) and adapter.ark_agent_id" in source
    assert "isinstance(adapter, ArkMaChatAdapter) and adapter.environment_id" in source


def test_ark_ma_machine_config_read_only_bash_prefixes_validation_and_adapter_wiring(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.control_plane.turn_driver.ark_ma_machine_config import (
        ARK_MANAGED_AGENT_NAMESPACE,
        ARK_MANAGED_AGENT_SCHEMA,
        normalize_ark_managed_agent_configuration,
        resolve_ark_ma_agent_binding,
    )

    normalized = normalize_ark_managed_agent_configuration(
        {
            "schema_version": ARK_MANAGED_AGENT_SCHEMA,
            "agent_bindings": {
                "peer-ro": {
                    "ark_agent_id": "agent-ro-1",
                    "read_only_tools": True,
                    "read_only_bash_prefixes": [
                        "  cli-tool   status  ",
                        "cli-tool status",
                        "cli-tool list",
                    ],
                }
            },
        }
    )
    assert normalized["agent_bindings"]["peer-ro"]["read_only_bash_prefixes"] == [
        "cli-tool status",
        "cli-tool list",
    ]

    with pytest.raises(ValueError, match="shell operators"):
        normalize_ark_managed_agent_configuration(
            {
                "schema_version": ARK_MANAGED_AGENT_SCHEMA,
                "agent_bindings": {
                    "peer-ro": {
                        "ark_agent_id": "agent-ro-1",
                        "read_only_tools": True,
                        "read_only_bash_prefixes": ["cli-tool status && rm -rf /"],
                    }
                },
            }
        )

    runtime_root = tmp_path / "runtime"
    cfg_path = runtime_root / "machine" / "configuration.json"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(
        json.dumps(
            {
                "schema_version": "loopx_machine_configuration_v0",
                "namespaces": {ARK_MANAGED_AGENT_NAMESPACE: normalized},
            }
        ),
        encoding="utf-8",
    )
    binding = resolve_ark_ma_agent_binding(runtime_root, managed_agent_id="peer-ro", environ={})
    assert binding.read_only_tools is True
    assert binding.read_only_bash_prefixes == ("cli-tool status", "cli-tool list")

    monkeypatch.setenv("LOOPX_ARK_MA_BASE_URL", "http://127.0.0.1:1/api/v3")
    monkeypatch.setenv("ARK_API_KEY", "test-key")
    adapter = ArkMaChatAdapter.start(
        work_dir=tmp_path,
        resume_thread_id="sesn-ro-existing",
        managed_agent_id="peer-ro",
        runtime_root=runtime_root,
    )
    assert adapter.default_read_only_tools is True
    assert adapter.default_read_only_bash_prefixes == ("cli-tool status", "cli-tool list")


@pytest.mark.parametrize(
    ("binding_mode", "expect_reattach_ready"),
    [
        (False, True),
        (None, False),
        (True, False),
    ],
)
def test_reattach_and_onboarding_readiness_honor_per_agent_use_model_auth_when_global_model_cred_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    binding_mode: bool | None,
    expect_reattach_ready: bool,
) -> None:
    """Explicit `use_model_auth=False` peers must pass readiness and reattach even when the
    global BYOK model credential env var is unset, while inherited/enabled peers still fail closed."""
    from loopx.agent_onboarding import build_agent_onboarding_packet

    state = _FakeMultiAgentMaState()
    server, base_url = _start_fake_server(state)
    try:
        runtime_root = tmp_path / "runtime"
        work_dir = tmp_path / "workspace"
        work_dir.mkdir()
        entry: dict[str, Any] = {"ark_agent_id": "agent-reattach-native-01"}
        if binding_mode is not None:
            entry["use_model_auth"] = binding_mode
        cfg_path = runtime_root / "machine" / "configuration.json"
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(
            json.dumps(
                {
                    "schema_version": "loopx_machine_configuration_v0",
                    "namespaces": {
                        ARK_MANAGED_AGENT_NAMESPACE: {
                            "schema_version": ARK_MANAGED_AGENT_SCHEMA,
                            "agent_bindings": {"worker-auth": entry},
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setenv("LOOPX_ARK_MA_BASE_URL", base_url)
        monkeypatch.setenv("ARK_API_KEY", "platform-base-key")
        monkeypatch.setenv("LOOPX_ARK_MA_MODEL_AUTH_ENV", "MISSING_BYOK_MODEL_KEY")
        monkeypatch.delenv("MISSING_BYOK_MODEL_KEY", raising=False)
        monkeypatch.delenv("LOOPX_ARK_MA_AGENT_ID", raising=False)
        monkeypatch.delenv("LOOPX_ARK_MA_CLI", raising=False)

        readiness = ark_ma_chat_readiness(runtime_root=runtime_root, managed_agent_id="worker-auth")
        assert bool(readiness.get("available")) is expect_reattach_ready, readiness
        if not expect_reattach_ready:
            assert readiness.get("unavailable_reason") == "api_key_not_set"

        onboarding = build_agent_onboarding_packet(
            project=work_dir,
            agent_type="ark-managed-agent",
            goal_id="goal-auth-reattach",
            agent_id="worker-auth",
            runtime_root_arg=str(runtime_root),
        )
        assert onboarding["ark_managed_agent_binding"]["transport_available"] is expect_reattach_ready

        # Seed an upstream completed turn and verify restart reattach outcome matches binding mode.
        upstream_sid = "sesn-reattach-auth-1"
        with state.lock:
            state.session_status[upstream_sid] = "idle"
            state.events_by_session[upstream_sid] = [
                {"id": "evt-user-1", "type": "user.message"},
                {
                    "id": "evt-done-2",
                    "type": "agent.message",
                    "content": [{"type": "text", "text": "adopted platform-native answer"}],
                },
                {
                    "id": "evt-idle-3",
                    "type": "session.status_idle",
                    "stop_reason": {"type": "end_turn"},
                },
            ]

        store = ChatSessionStore(runtime_root)
        session = store.create_session(
            goal_id="goal-auth-reattach",
            managed_agent_id="worker-auth",
            managed_workspace_path=str(work_dir),
            agent_id=ARK_MA_CHAT_AGENT_ID,
            executor_endpoint_id=ARK_MA_CHAT_AGENT_ID,
            adapter_kind=ARK_MA_CHAT_ADAPTER_KIND,
            upstream_thread_id=upstream_sid,
            upstream_mode="default",
            channel_id="agent.worker-auth",
        )
        turn, _ = store.create_turn(
            session["session_id"],
            client_turn_id="client-reattach-auth-1",
            message="original work",
            origin="web",
        )
        store.update_turn(
            session["session_id"],
            turn["turn_id"],
            expected_statuses={"queued", "starting", "running"},
            status="running",
            upstream_turn_id=format_ark_ma_upstream_turn_id(upstream_sid, "evt-user-1"),
        )
        lock_path = store.turn_execution_lock_path(session["session_id"], turn["turn_id"])
        from loopx.file_lock import (
            _lock_id,
            lock_holder_host_label,
            lock_holder_machine_id,
            lock_holder_path,
        )
        holder_path = lock_holder_path(lock_path)
        holder_path.parent.mkdir(parents=True, exist_ok=True)
        holder_record: dict[str, Any] = {
            "schema_version": "loopx_file_lock_holder_v1",
            "pid": 99999999,
            "host": lock_holder_host_label(),
            "lock_id": _lock_id(lock_path),
            "agent_id": "loopx-chat",
            "operation": "execute_chat_turn",
            "policy": "single_flight",
            "acquired_at": "2026-12-13T00:00:00Z",
        }
        mid = lock_holder_machine_id()
        if mid is not None:
            holder_record["machine_id"] = mid
        holder_path.write_text(json.dumps(holder_record), encoding="utf-8")

        controller = ChatRuntimeController(store=store, codex_bin="codex")
        try:
            controller.recover_exited_turn(session["session_id"], turn["turn_id"])
            deadline = time.monotonic() + 10.0
            final_turn = store.load_turn(session["session_id"], turn["turn_id"])
            while time.monotonic() < deadline and final_turn and final_turn.get("status") in {"starting", "running", "completing"}:
                time.sleep(0.05)
                final_turn = store.load_turn(session["session_id"], turn["turn_id"])
            assert final_turn is not None
            if expect_reattach_ready:
                assert final_turn["status"] == "completed", final_turn
                assert final_turn["response"]["message"] == "adopted platform-native answer"
            else:
                assert final_turn["status"] == "failed", final_turn
                assert final_turn["error_code"] == "server_restarted"
        finally:
            controller.close()
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize(
    "scenario",
    ["intact", "workspace_relocated", "goal_instance_replaced", "toctou_under_lock"],
)
def test_ark_ma_reattach_revalidates_registered_session_before_resuming(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scenario: str
) -> None:
    """Startup / exited-turn reattach must fail obsolete turns when workspace or Goal instance changed."""
    import shutil
    from loopx.capabilities.native_chat.steward_managed_mode import (
        registered_managed_session_identity,
    )
    from loopx.chat.ark_ma_reattach import run_ark_ma_reattach
    from loopx.chat_runtime import _TurnEventBuffer
    from loopx.file_lock import (
        _lock_id,
        lock_holder_host_label,
        lock_holder_machine_id,
        lock_holder_path,
    )

    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    work_dir = tmp_path / "workspace-orig"
    work_dir.mkdir()
    registry_path = tmp_path / "registry.json"
    goal_id = f"goal-reattach-{scenario}"
    agent_id = "worker-reg"

    def _write_reg(repo_path: Path, instance_id: str) -> None:
        registry_path.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "runtime_root": str(runtime_root),
                    "goals": [
                        {
                            "id": goal_id,
                            "goal_instance_id": instance_id,
                            "name": "Reattach Reg Test",
                            "repo": str(repo_path.resolve()),
                            "status": "active",
                            "registered_agents": [agent_id],
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )

    _write_reg(work_dir, "ginst-orig-0001")
    identity = registered_managed_session_identity(
        registry_path=registry_path,
        goal_id=goal_id,
        agent_id=agent_id,
        workspace=work_dir,
    )

    state = _FakeMultiAgentMaState()
    upstream_sid = "sid-reattach-reg-1"
    with state.lock:
        state.session_status[upstream_sid] = "idle"
        state.events_by_session[upstream_sid] = [
            {"id": "evt-user-1", "type": "user.message"},
            {
                "id": "evt-done-2",
                "type": "agent.message",
                "content": [{"type": "text", "text": "adopted intact registration answer"}],
            },
            {"id": "evt-idle-3", "type": "session.status_idle", "stop_reason": {"type": "end_turn"}},
        ]
    server, base_url = _start_fake_server(state)
    try:
        cfg_path = machine_configuration_store_path(runtime_root)
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(
            json.dumps(
                {
                    "schema_version": "loopx_machine_configuration_v0",
                    "namespaces": {
                        ARK_MANAGED_AGENT_NAMESPACE: {
                            "schema_version": ARK_MANAGED_AGENT_SCHEMA,
                            "agent_bindings": {
                                agent_id: {
                                    "ark_agent_id": "ark-agent-reg",
                                    "use_model_auth": False,
                                }
                            },
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setenv("LOOPX_ARK_MA_BASE_URL", base_url)
        monkeypatch.setenv("ARK_API_KEY", "platform-base-key")
        monkeypatch.delenv("LOOPX_ARK_MA_AGENT_ID", raising=False)
        monkeypatch.delenv("LOOPX_ARK_MA_CLI", raising=False)
        store = ChatSessionStore(runtime_root)
        session = store.create_session(
            goal_id=goal_id,
            goal_instance_id=identity["goal_instance_id"],
            managed_agent_id=agent_id,
            managed_workspace_path=str(work_dir.resolve()),
            agent_id=ARK_MA_CHAT_AGENT_ID,
            executor_endpoint_id=ARK_MA_CHAT_AGENT_ID,
            adapter_kind=ARK_MA_CHAT_ADAPTER_KIND,
            upstream_thread_id=upstream_sid,
            upstream_mode="default",
            channel_id=identity["channel_id"],
        )
        turn, _ = store.create_turn(
            session["session_id"],
            client_turn_id=f"client-{scenario}",
            message="original work",
            origin="web",
        )
        store.update_turn(
            session["session_id"],
            turn["turn_id"],
            expected_statuses={"queued", "starting", "running"},
            status="running",
            upstream_turn_id=format_ark_ma_upstream_turn_id(upstream_sid, "evt-user-1"),
        )
        lock_path = store.turn_execution_lock_path(session["session_id"], turn["turn_id"])
        holder_path = lock_holder_path(lock_path)
        holder_path.parent.mkdir(parents=True, exist_ok=True)
        holder_record: dict[str, Any] = {
            "schema_version": "loopx_file_lock_holder_v1",
            "pid": 99999999,
            "host": lock_holder_host_label(),
            "lock_id": _lock_id(lock_path),
            "agent_id": "loopx-chat",
            "operation": "execute_chat_turn",
            "policy": "single_flight",
            "acquired_at": "2026-12-13T00:00:00Z",
        }
        mid = lock_holder_machine_id()
        if mid is not None:
            holder_record["machine_id"] = mid
        holder_path.write_text(json.dumps(holder_record), encoding="utf-8")

        if scenario == "workspace_relocated":
            moved_dir = tmp_path / "workspace-moved"
            shutil.move(str(work_dir), str(moved_dir))
            _write_reg(moved_dir, "ginst-orig-0001")
        elif scenario in {"goal_instance_replaced", "toctou_under_lock"}:
            _write_reg(work_dir, "ginst-replaced-9999")

        controller = ChatRuntimeController(
            store=store,
            registry_path=registry_path,
            codex_bin="codex",
        )
        try:
            if scenario == "toctou_under_lock":
                done = threading.Event()
                run_ark_ma_reattach(
                    controller=controller,
                    session_id=session["session_id"],
                    turn_id=turn["turn_id"],
                    anchor_event_id="evt-user-1",
                    work_dir=work_dir,
                    done_event=done,
                    event_buffer_cls=_TurnEventBuffer,
                )
            else:
                controller.recover_exited_turn(session["session_id"], turn["turn_id"])
            deadline = time.monotonic() + 10.0
            final_turn = store.load_turn(session["session_id"], turn["turn_id"])
            while (
                time.monotonic() < deadline
                and final_turn
                and final_turn.get("status") in {"starting", "running", "completing"}
            ):
                time.sleep(0.05)
                final_turn = store.load_turn(session["session_id"], turn["turn_id"])
            assert final_turn is not None
            if scenario == "intact":
                assert final_turn["status"] == "completed", final_turn
                assert final_turn["response"]["message"] == "adopted intact registration answer"
            else:
                assert final_turn["status"] == "failed", final_turn
                assert state.tool_results_received == []
                assert state.user_message_posts == 0
        finally:
            controller.close()
    finally:
        server.shutdown()
        server.server_close()


def test_ark_ma_reattach_uses_registered_independent_worktree_for_self_hosted_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Restart reattach must execute self-hosted tools inside the registered Git worktree, not project root."""
    import subprocess
    from loopx.capabilities.native_chat.steward_managed_mode import (
        registered_managed_session_identity,
    )
    from loopx.capabilities.native_chat.managed_worktree import (
        _branch_source,
        _checkout,
    )
    from loopx.file_lock import (
        _lock_id,
        lock_holder_host_label,
        lock_holder_machine_id,
        lock_holder_path,
    )

    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    project_root = tmp_path / "repo-root"
    project_root.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=project_root, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=project_root, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=project_root, check=True)
    (project_root / "target.txt").write_text("PROJECT_ROOT_MARKER\n", encoding="utf-8")
    subprocess.run(["git", "add", "target.txt"], cwd=project_root, check=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=project_root, check=True, capture_output=True)

    store = ChatSessionStore(runtime_root)
    session_token = "a" * 32
    wt_name = "loopx-" + session_token
    wt_branch = "codex/" + wt_name
    wt_dir = (store.root / "worktrees" / wt_name / project_root.name).resolve()
    registration = _checkout(project_root.resolve(), wt_dir, wt_branch)
    tip = subprocess.run(
        ["git", "-C", str(wt_dir), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    branch_source = _branch_source(project_root.resolve(), wt_branch, tip)
    (wt_dir / "target.txt").write_text("WORKTREE_MARKER\n", encoding="utf-8")

    registry_path = tmp_path / "registry.json"
    goal_id = "goal-reattach-wt"
    agent_id = "worker-wt"
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "runtime_root": str(runtime_root),
                "goals": [
                    {
                        "id": goal_id,
                        "goal_instance_id": "ginst-wt-0001",
                        "name": "Reattach Worktree Test",
                        "repo": str(project_root.resolve()),
                        "status": "active",
                        "registered_agents": [agent_id],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    identity = registered_managed_session_identity(
        registry_path=registry_path,
        goal_id=goal_id,
        agent_id=agent_id,
        workspace=project_root,
    )

    state = _FakeMultiAgentMaState()
    upstream_sid = "sid-reattach-wt-1"
    with state.lock:
        state.session_status[upstream_sid] = "idle"
        state.events_by_session[upstream_sid] = [
            {"id": "evt-user-1", "type": "user.message", "content": [{"type": "text", "text": "read target file"}]},
            {
                "id": "evt-tool-2",
                "type": "agent.tool_use",
                "name": "read",
                "input": {"path": "target.txt"},
            },
            {
                "id": "evt-idle-req-3",
                "type": "session.status_idle",
                "stop_reason": {"type": "requires_action", "event_ids": ["evt-tool-2"]},
            },
        ]
    server, base_url = _start_fake_server(state)
    try:
        cfg_path = machine_configuration_store_path(runtime_root)
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(
            json.dumps(
                {
                    "schema_version": "loopx_machine_configuration_v0",
                    "namespaces": {
                        ARK_MANAGED_AGENT_NAMESPACE: {
                            "schema_version": ARK_MANAGED_AGENT_SCHEMA,
                            "agent_bindings": {
                                agent_id: {
                                    "ark_agent_id": "ark-agent-wt",
                                    "use_model_auth": False,
                                }
                            },
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setenv("LOOPX_ARK_MA_BASE_URL", base_url)
        monkeypatch.setenv("ARK_API_KEY", "platform-base-key")
        monkeypatch.setenv("LOOPX_ARK_MA_SELF_HOSTED_TOOLS", "1")
        monkeypatch.delenv("LOOPX_ARK_MA_AGENT_ID", raising=False)
        monkeypatch.delenv("LOOPX_ARK_MA_CLI", raising=False)

        session = store.create_session(
            session_id=session_token,
            goal_id=goal_id,
            goal_instance_id=identity["goal_instance_id"],
            managed_agent_id=agent_id,
            managed_workspace_path=str(project_root.resolve()),
            agent_id=ARK_MA_CHAT_AGENT_ID,
            executor_endpoint_id=ARK_MA_CHAT_AGENT_ID,
            adapter_kind=ARK_MA_CHAT_ADAPTER_KIND,
            upstream_thread_id=upstream_sid,
            upstream_mode="default",
            channel_id=identity["channel_id"],
        )
        store.bind_managed_worktree(session, wt_dir, registration, source=branch_source)
        session = store.load_session(session["session_id"])
        assert session is not None
        turn, _ = store.create_turn(
            session["session_id"],
            client_turn_id="client-wt-1",
            message="read target file",
            origin="web",
        )
        store.update_turn(
            session["session_id"],
            turn["turn_id"],
            expected_statuses={"queued", "starting", "running"},
            status="running",
            upstream_turn_id=format_ark_ma_upstream_turn_id(upstream_sid, "evt-user-1"),
        )
        lock_path = store.turn_execution_lock_path(session["session_id"], turn["turn_id"])
        holder_path = lock_holder_path(lock_path)
        holder_path.parent.mkdir(parents=True, exist_ok=True)
        holder_record: dict[str, Any] = {
            "schema_version": "loopx_file_lock_holder_v1",
            "pid": 99999999,
            "host": lock_holder_host_label(),
            "lock_id": _lock_id(lock_path),
            "agent_id": "loopx-chat",
            "operation": "execute_chat_turn",
            "policy": "single_flight",
            "acquired_at": "2026-12-13T00:00:00Z",
        }
        mid = lock_holder_machine_id()
        if mid is not None:
            holder_record["machine_id"] = mid
        holder_path.write_text(json.dumps(holder_record), encoding="utf-8")

        controller = ChatRuntimeController(
            store=store,
            registry_path=registry_path,
            codex_bin="codex",
        )
        try:
            controller.recover_exited_turn(session["session_id"], turn["turn_id"])
            deadline = time.monotonic() + 10.0
            final_turn = store.load_turn(session["session_id"], turn["turn_id"])
            while (
                time.monotonic() < deadline
                and final_turn
                and final_turn.get("status") in {"starting", "running", "completing"}
            ):
                time.sleep(0.05)
                final_turn = store.load_turn(session["session_id"], turn["turn_id"])
            assert final_turn is not None
            assert final_turn["status"] == "completed", final_turn
            assert state.user_message_posts == 0
            assert len(state.tool_results_received) == 1
            rendered = json.dumps(state.tool_results_received[0], ensure_ascii=False)
            assert "WORKTREE_MARKER" in rendered
            assert "PROJECT_ROOT_MARKER" not in rendered
        finally:
            controller.close()
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize(
    "timestamps",
    [
        None,
        {
            "evt-u-1": "2026-12-15T10:30:01.000Z",
            "evt-msg-1": "2026-12-15T10:30:01.100Z",
            "evt-idle-1": "2026-12-15T10:30:01.200Z",
            "evt-u-2": "2026-12-15T10:30:01.300Z",
            "evt-msg-2": "2026-12-15T10:30:01.400Z",
            "evt-idle-2": "2026-12-15T10:30:01.500Z",
        },
        {
            "evt-u-1": "2026-12-15T10:30:01Z",
            "evt-msg-1": "2026-12-15T10:30:01.100Z",
            "evt-idle-1": "2026-12-15T10:30:01.200Z",
            "evt-u-2": "2026-12-15T10:30:01.300Z",
            "evt-msg-2": "2026-12-15T10:30:01.400Z",
            "evt-idle-2": "2026-12-15T10:30:01.500Z",
        },
        {
            "evt-u-1": "2026-12-15T10:30:01Z",
            "evt-msg-1": "2026-12-15T10:30:01.000Z",
            "evt-idle-1": "2026-12-15T10:30:01+00:00",
            "evt-u-2": "2026-12-15T10:30:01.000000Z",
            "evt-msg-2": "2026-12-15T10:30:01.000Z",
            "evt-idle-2": "2026-12-15T10:30:01Z",
        },
    ],
    ids=[
        "no-timestamps",
        "uniform-millis",
        "mixed-whole-second-and-millis",
        "same-instant-different-representations",
    ],
)
def test_ark_ma_reattach_descending_page_anchor_at_index_zero_waits_for_new_answer(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    timestamps: dict[str, str] | None,
) -> None:
    """Regression: descending /events page with anchor at index 0 must never complete with prior turn answer."""
    from loopx.capabilities.native_chat.steward_managed_mode import (
        registered_managed_session_identity,
    )
    from loopx.file_lock import (
        _lock_id,
        lock_holder_host_label,
        lock_holder_machine_id,
        lock_holder_path,
    )

    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    project_root = tmp_path / "repo"
    project_root.mkdir()
    registry_path = tmp_path / "registry.json"
    goal_id = "goal-reattach-desc"
    agent_id = "worker-desc"
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "runtime_root": str(runtime_root),
                "goals": [
                    {
                        "id": goal_id,
                        "goal_instance_id": "ginst-desc-0001",
                        "name": "Reattach Desc Order Test",
                        "repo": str(project_root.resolve()),
                        "status": "active",
                        "registered_agents": [agent_id],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    identity = registered_managed_session_identity(
        registry_path=registry_path,
        goal_id=goal_id,
        agent_id=agent_id,
        workspace=project_root,
    )
    upstream_sid = "sid-reattach-desc-1"
    poll_state = {"event_polls": 0, "user_posts": 0}

    class _DescendingHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def _send(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path.endswith("/events"):
                poll_state["event_polls"] += 1

                def _with_ts(item: dict[str, Any]) -> dict[str, Any]:
                    if not timestamps:
                        return item
                    ts_val = timestamps.get(str(item["id"]))
                    return {**item, "created_at": ts_val} if ts_val else item

                # Descending order (newest first): anchor is at index 0 on polls 1-2!
                prior_desc = [
                    _with_ts({"id": "evt-u-2", "type": "user.message", "content": [{"type": "text", "text": "question two"}]}),
                    _with_ts({"id": "evt-idle-1", "type": "session.status_idle", "stop_reason": {"type": "end_turn"}}),
                    _with_ts({"id": "evt-msg-1", "type": "agent.message", "content": [{"type": "text", "text": "ANSWER_ONE"}]}),
                    _with_ts({"id": "evt-u-1", "type": "user.message", "content": [{"type": "text", "text": "question one"}]}),
                ]
                if poll_state["event_polls"] >= 3:
                    data = [
                        _with_ts({"id": "evt-idle-2", "type": "session.status_idle", "stop_reason": {"type": "end_turn"}}),
                        _with_ts({"id": "evt-msg-2", "type": "agent.message", "content": [{"type": "text", "text": "ANSWER_TWO"}]}),
                        *prior_desc,
                    ]
                else:
                    data = prior_desc
                self._send(200, {"data": data, "has_more": False})
                return
            status = "idle" if poll_state["event_polls"] >= 3 else "running"
            self._send(200, {"id": upstream_sid, "status": status})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(length) if length else b"{}"
            if b"user.message" in raw:
                poll_state["user_posts"] += 1
            self._send(200, {"data": []})

    server = ThreadingHTTPServer(("127.0.0.1", 0), _DescendingHandler)
    port = server.server_address[1]
    base_url = f"http://127.0.0.1:{port}/api/v3"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        cfg_path = machine_configuration_store_path(runtime_root)
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(
            json.dumps(
                {
                    "schema_version": "loopx_machine_configuration_v0",
                    "namespaces": {
                        ARK_MANAGED_AGENT_NAMESPACE: {
                            "schema_version": ARK_MANAGED_AGENT_SCHEMA,
                            "agent_bindings": {
                                agent_id: {
                                    "ark_agent_id": "ark-agent-desc",
                                    "use_model_auth": False,
                                }
                            },
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setenv("LOOPX_ARK_MA_BASE_URL", base_url)
        monkeypatch.setenv("ARK_API_KEY", "platform-base-key")
        monkeypatch.delenv("LOOPX_ARK_MA_AGENT_ID", raising=False)
        monkeypatch.delenv("LOOPX_ARK_MA_CLI", raising=False)

        store = ChatSessionStore(runtime_root)
        session = store.create_session(
            goal_id=goal_id,
            goal_instance_id=identity["goal_instance_id"],
            managed_agent_id=agent_id,
            managed_workspace_path=str(project_root.resolve()),
            agent_id=ARK_MA_CHAT_AGENT_ID,
            executor_endpoint_id=ARK_MA_CHAT_AGENT_ID,
            adapter_kind=ARK_MA_CHAT_ADAPTER_KIND,
            upstream_thread_id=upstream_sid,
            upstream_mode="default",
            channel_id=identity["channel_id"],
        )
        turn, _ = store.create_turn(
            session["session_id"],
            client_turn_id="client-desc-2",
            message="question two",
            origin="web",
        )
        store.update_turn(
            session["session_id"],
            turn["turn_id"],
            expected_statuses={"queued", "starting", "running"},
            status="running",
            upstream_turn_id=format_ark_ma_upstream_turn_id(upstream_sid, "evt-u-2"),
        )
        lock_path = store.turn_execution_lock_path(session["session_id"], turn["turn_id"])
        holder_path = lock_holder_path(lock_path)
        holder_path.parent.mkdir(parents=True, exist_ok=True)
        holder_record: dict[str, Any] = {
            "schema_version": "loopx_file_lock_holder_v1",
            "pid": 99999999,
            "host": lock_holder_host_label(),
            "lock_id": _lock_id(lock_path),
            "agent_id": "loopx-chat",
            "operation": "execute_chat_turn",
            "policy": "single_flight",
            "acquired_at": "2026-12-15T00:00:00Z",
        }
        mid = lock_holder_machine_id()
        if mid is not None:
            holder_record["machine_id"] = mid
        holder_path.write_text(json.dumps(holder_record), encoding="utf-8")

        controller = ChatRuntimeController(
            store=store,
            registry_path=registry_path,
            codex_bin="codex",
        )
        try:
            controller.recover_exited_turn(session["session_id"], turn["turn_id"])
            deadline = time.monotonic() + 10.0
            final_turn = store.load_turn(session["session_id"], turn["turn_id"])
            while (
                time.monotonic() < deadline
                and final_turn
                and final_turn.get("status") in {"starting", "running", "completing"}
            ):
                time.sleep(0.05)
                final_turn = store.load_turn(session["session_id"], turn["turn_id"])
            assert final_turn is not None
            assert final_turn["status"] == "completed", final_turn
            assert poll_state["user_posts"] == 0
            assert (final_turn.get("response") or {}).get("message") == "ANSWER_TWO"
        finally:
            controller.close()
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("entry_mode", ["start_turn", "reattach_turn"])
@pytest.mark.parametrize("control_mode", ["normal", "explicit_stop", "core_shutdown"])
def test_ark_ma_tool_boundary_distinguishes_core_shutdown_detach_from_explicit_stop(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    entry_mode: str,
    control_mode: str,
) -> None:
    """Core shutdown during local tool execution must detach without sending user.interrupt or user.tool_result."""
    from collections.abc import Mapping
    from loopx.chat import ark_ma_chat_adapter as adapter_mod
    from loopx.chat.ark_ma_chat_adapter import ArkMaChatAdapter, ArkMaShutdownDetachedError
    from loopx.chat_runtime import ChatRuntimeController
    from loopx.chat_store import ChatSessionStore
    from loopx.control_plane.turn_driver.ark_ma_http_transport import ArkMaHttpClient
    from loopx.control_plane.turn_driver.ark_ma_self_hosted_tools import (
        build_workspace_self_hosted_tool_executor,
    )

    work_dir = tmp_path / "workspace"
    work_dir.mkdir()
    (work_dir / "note.txt").write_text("hello from workspace\n", encoding="utf-8")

    upstream_sid = f"sid-tool-boundary-{entry_mode}-{control_mode}"
    posted_events: list[dict[str, Any]] = []
    events_store: list[dict[str, Any]] = [
        {"id": "evt-u-1", "type": "user.message", "content": [{"type": "text", "text": "read note.txt"}]},
        {
            "id": "call-read-1",
            "type": "agent.tool_use",
            "name": "read",
            "evaluated_permission": "allow",
            "input": {"file_path": "note.txt"},
        },
        {
            "id": "evt-ra-1",
            "type": "session.status_idle",
            "stop_reason": {"type": "requires_action", "event_ids": ["call-read-1"]},
        },
    ]
    if entry_mode == "start_turn":
        events_store.clear()

    class _ToolBoundaryHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def _send(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path.endswith("/events"):
                self._send(200, {"data": list(events_store), "has_more": False})
                return
            status = "idle" if any(
                str(ev.get("type")) == "session.status_idle" for ev in events_store[-1:]
            ) else "running"
            self._send(200, {"id": upstream_sid, "status": status})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            path = self.path.split("?", 1)[0]
            if path.endswith("/sessions"):
                self._send(200, {"id": upstream_sid, "status": "idle"})
                return
            for ev in body.get("events") or []:
                posted_events.append(ev)
                ev_type = str(ev.get("type") or "")
                if ev_type == "user.message":
                    events_store.extend(
                        [
                            {"id": "evt-u-1", "type": "user.message", "content": ev.get("content", [])},
                            {
                                "id": "call-read-1",
                                "type": "agent.tool_use",
                                "name": "read",
                                "evaluated_permission": "allow",
                                "input": {"file_path": "note.txt"},
                            },
                            {
                                "id": "evt-ra-1",
                                "type": "session.status_idle",
                                "stop_reason": {"type": "requires_action", "event_ids": ["call-read-1"]},
                            },
                        ]
                    )
                    self._send(200, {"data": [{"id": "evt-u-1", "type": "user.message"}]})
                    return
                if ev_type == "user.tool_result":
                    events_store.extend(
                        [
                            {"id": "evt-tr-1", "type": "user.tool_result", "tool_use_id": ev.get("tool_use_id")},
                            {"id": "evt-msg-1", "type": "agent.message", "content": [{"type": "text", "text": "DONE_READ"}]},
                            {"id": "evt-done-1", "type": "session.status_idle", "stop_reason": {"type": "end_turn"}},
                        ]
                    )
                    self._send(200, {"data": [{"id": "evt-tr-1", "type": "user.tool_result"}]})
                    return
                if ev_type == "user.interrupt":
                    events_store.extend(
                        [
                            {"id": "evt-int-1", "type": "user.interrupt"},
                            {"id": "evt-int-idle", "type": "session.status_idle", "stop_reason": {"type": "end_turn"}},
                        ]
                    )
                    self._send(200, {"data": [{"id": "evt-int-1", "type": "user.interrupt"}]})
                    return
            self._send(200, {"data": []})

    server = ThreadingHTTPServer(("127.0.0.1", 0), _ToolBoundaryHandler)
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()
    host, port = server.server_address
    monkeypatch.setenv("ARK_API_KEY", "plat-key-tool-boundary-test")

    tool_entered = threading.Event()
    allow_tool_return = threading.Event()
    real_builder = build_workspace_self_hosted_tool_executor

    def paused_builder(*args: Any, **kwargs: Any) -> Any:
        base_exec = real_builder(*args, **kwargs)

        def _wrapped(ev: Mapping[str, Any], rem: float | None) -> tuple[str, bool]:
            out = base_exec(ev, rem)
            tool_entered.set()
            assert allow_tool_return.wait(timeout=5.0)
            return out

        return _wrapped

    monkeypatch.setattr(adapter_mod, "build_workspace_self_hosted_tool_executor", paused_builder)

    client = ArkMaHttpClient(
        base_url=f"http://{host}:{port}",
        api_key_env="ARK_API_KEY",
        poll_interval_seconds=0.02,
        environ={"ARK_API_KEY": "plat-key-tool-boundary-test"},
    )
    adapter = ArkMaChatAdapter(
        work_dir=work_dir,
        ark_agent_id="agent-tool-boundary",
        session_id=upstream_sid if entry_mode == "reattach_turn" else "",
        environment_id="env-tool-boundary",
        timeout_sec=10.0,
        client=client,
        self_hosted_tools=True,
    )

    outcome: dict[str, Any] = {}

    def _run_adapter() -> None:
        try:
            if entry_mode == "start_turn":
                outcome["result"] = adapter.start_turn(
                    "read note.txt",
                    event_sink=lambda *_args: None,
                )
            else:
                outcome["result"] = adapter.reattach_turn(
                    anchor_event_id="evt-u-1",
                    event_sink=lambda *_args: None,
                )
        except BaseException as exc:  # noqa: BLE001
            outcome["exc"] = exc

    worker = threading.Thread(target=_run_adapter, daemon=True)
    worker.start()
    try:
        assert tool_entered.wait(timeout=1.5), f"tool_executor did not start: outcome={outcome!r} posted={posted_events!r}"
        if control_mode == "normal":
            allow_tool_return.set()
            worker.join(timeout=5.0)
            assert not worker.is_alive()
            assert "exc" not in outcome, outcome
            assert outcome["result"]["message"] == "DONE_READ"
            assert sum(1 for ev in posted_events if ev.get("type") == "user.tool_result") == 1
            assert sum(1 for ev in posted_events if ev.get("type") == "user.interrupt") == 0
        elif control_mode == "explicit_stop":
            adapter.interrupt_turn()
            allow_tool_return.set()
            worker.join(timeout=5.0)
            assert not worker.is_alive()
            assert "exc" not in outcome, outcome
            assert sum(1 for ev in posted_events if ev.get("type") == "user.tool_result") == 0
            assert sum(1 for ev in posted_events if ev.get("type") == "user.interrupt") == 1
        else:
            controller = ChatRuntimeController(store=ChatSessionStore(tmp_path / "chat-store"), codex_bin="codex")
            controller.adapters = {"s-tool-boundary": adapter}
            controller.close()
            allow_tool_return.set()
            worker.join(timeout=5.0)
            assert not worker.is_alive()
            assert isinstance(outcome.get("exc"), ArkMaShutdownDetachedError), outcome
            assert sum(1 for ev in posted_events if ev.get("type") == "user.tool_result") == 0
            assert sum(1 for ev in posted_events if ev.get("type") == "user.interrupt") == 0
    finally:
        allow_tool_return.set()
        server.shutdown()
        server.server_close()


def test_ark_ma_list_session_events_halves_limit_on_incomplete_read() -> None:
    """Large /events?limit=50 pages truncated with IncompleteRead must step down limit instead of failing the turn."""
    from urllib.parse import parse_qs, urlparse
    from loopx.control_plane.turn_driver.ark_ma_http_transport import ArkMaHttpClient

    requested_limits: list[int] = []
    all_events = [
        {"id": "evt-new-idle", "type": "session.status_idle", "stop_reason": {"type": "end_turn"}},
        {"id": "evt-new-msg", "type": "agent.message", "content": [{"type": "text", "text": "RECOVERED_AFTER_STEPDOWN"}]},
        {"id": "evt-anchor", "type": "user.message", "content": [{"type": "text", "text": "question"}]},
    ]

    class _TruncatingHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            qs = parse_qs(parsed.query)
            lim = int(qs.get("limit", ["50"])[0])
            requested_limits.append(lim)
            if lim > 12:
                # Advertise a larger Content-Length than written so stdlib raises http.client.IncompleteRead.
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", "600000")
                self.end_headers()
                self.wfile.write(b'{"data": [{"id": "partial"')
                self.wfile.flush()
                self.close_connection = True
                return
            body = json.dumps({"data": all_events[:lim], "has_more": False}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _TruncatingHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    try:
        client = ArkMaHttpClient(
            base_url=f"http://{host}:{port}",
            api_key_env="ARK_API_KEY",
            environ={"ARK_API_KEY": "plat-key-stepdown-test"},
        )
        events = client._list_session_events("sesn-big-page", anchor_event_id="evt-anchor", limit=50)
        assert [ev["id"] for ev in events] == ["evt-anchor", "evt-new-msg", "evt-new-idle"]
        assert 50 in requested_limits
        assert 25 in requested_limits
        assert 12 in requested_limits
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("first_entry", ["start_turn", "reattach_turn"])
def test_ark_ma_mutating_edit_does_not_replay_across_shutdown_detach_and_reattach(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    first_entry: str,
) -> None:
    """An edit that wrote to disk before shutdown detach must reuse its receipt on reattach and never edit twice."""
    from collections.abc import Mapping
    from loopx.chat import ark_ma_chat_adapter as adapter_mod
    from loopx.chat.ark_ma_chat_adapter import ArkMaChatAdapter, ArkMaShutdownDetachedError
    from loopx.chat_runtime import ChatRuntimeController
    from loopx.chat_store import ChatSessionStore
    from loopx.control_plane.turn_driver.ark_ma_http_transport import (
        ArkMaClientError,
        ArkMaHttpClient,
        _ArkMaToolReceiptStore,
    )
    from loopx.control_plane.turn_driver.ark_ma_self_hosted_tools import (
        build_workspace_self_hosted_tool_executor,
    )

    work_dir = tmp_path / "ws-edit"
    work_dir.mkdir()
    note = work_dir / "note.txt"
    note.write_text("sample\n", encoding="utf-8")
    receipt_dir = tmp_path / "receipts"

    upstream_sid = f"sid-edit-reattach-{first_entry}"
    posted_events: list[dict[str, Any]] = []
    events_store: list[dict[str, Any]] = (
        []
        if first_entry == "start_turn"
        else [
            {"id": "evt-u-edit-1", "type": "user.message", "content": [{"type": "text", "text": "edit note"}]},
            {
                "id": "call-edit-1",
                "type": "agent.tool_use",
                "name": "edit",
                "evaluated_permission": "allow",
                "input": {"file_path": "note.txt", "old_string": "sample", "new_string": "new sample"},
            },
            {
                "id": "evt-ra-edit-1",
                "type": "session.status_idle",
                "stop_reason": {"type": "requires_action", "event_ids": ["call-edit-1"]},
            },
        ]
    )

    class _EditHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def _send(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path.endswith("/events"):
                self._send(200, {"data": list(events_store), "has_more": False})
                return
            status = "idle" if events_store and events_store[-1].get("type") == "session.status_idle" else "running"
            self._send(200, {"id": upstream_sid, "status": status})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            path = self.path.split("?", 1)[0]
            if path.endswith("/sessions"):
                self._send(200, {"id": upstream_sid, "status": "idle"})
                return
            for ev in body.get("events") or []:
                posted_events.append(ev)
                ev_type = str(ev.get("type") or "")
                if ev_type == "user.message":
                    events_store.extend(
                        [
                            {"id": "evt-u-edit-1", "type": "user.message", "content": ev.get("content", [])},
                            {
                                "id": "call-edit-1",
                                "type": "agent.tool_use",
                                "name": "edit",
                                "evaluated_permission": "allow",
                                "input": {"file_path": "note.txt", "old_string": "sample", "new_string": "new sample"},
                            },
                            {
                                "id": "evt-ra-edit-1",
                                "type": "session.status_idle",
                                "stop_reason": {"type": "requires_action", "event_ids": ["call-edit-1"]},
                            },
                        ]
                    )
                    self._send(200, {"data": [{"id": "evt-u-edit-1", "type": "user.message"}]})
                    return
                if ev_type == "user.tool_result":
                    events_store.extend(
                        [
                            {"id": "evt-tr-edit-1", "type": "user.tool_result", "tool_use_id": ev.get("tool_use_id")},
                            {"id": "evt-msg-edit-1", "type": "agent.message", "content": [{"type": "text", "text": "EDIT_DONE"}]},
                            {"id": "evt-idle-edit-1", "type": "session.status_idle", "stop_reason": {"type": "end_turn"}},
                        ]
                    )
                    self._send(200, {"data": [{"id": "evt-tr-edit-1", "type": "user.tool_result"}]})
                    return
            self._send(200, {"data": []})

    server = ThreadingHTTPServer(("127.0.0.1", 0), _EditHandler)
    srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
    srv_thread.start()
    host, port = server.server_address

    edit_completed = threading.Event()
    release_edit = threading.Event()
    exec_calls = 0
    real_builder = build_workspace_self_hosted_tool_executor

    def pausing_builder(*args: Any, **kwargs: Any) -> Any:
        base_exec = real_builder(*args, **kwargs)

        def _wrapped(ev: Mapping[str, Any], rem: float | None) -> tuple[str, bool]:
            nonlocal exec_calls
            exec_calls += 1
            out = base_exec(ev, rem)
            if exec_calls == 1:
                edit_completed.set()
                assert release_edit.wait(timeout=5.0)
            return out

        return _wrapped

    monkeypatch.setattr(adapter_mod, "build_workspace_self_hosted_tool_executor", pausing_builder)
    try:
        client1 = ArkMaHttpClient(
            base_url=f"http://{host}:{port}",
            api_key_env="ARK_API_KEY",
            poll_interval_seconds=0.02,
            environ={"ARK_API_KEY": "plat-edit-reattach-key"},
        )
        adapter1 = ArkMaChatAdapter(
            work_dir=work_dir,
            ark_agent_id="agent-edit-reattach",
            session_id=upstream_sid if first_entry == "reattach_turn" else "",
            environment_id="env-edit",
            timeout_sec=10.0,
            client=client1,
            self_hosted_tools=True,
            tool_receipt_dir=receipt_dir,
        )
        outcome1: dict[str, Any] = {}

        def _run1() -> None:
            try:
                if first_entry == "start_turn":
                    outcome1["res"] = adapter1.start_turn("edit note", event_sink=lambda *_a: None)
                else:
                    outcome1["res"] = adapter1.reattach_turn(anchor_event_id="evt-u-edit-1", event_sink=lambda *_a: None)
            except BaseException as exc:  # noqa: BLE001
                outcome1["exc"] = exc

        t1 = threading.Thread(target=_run1, daemon=True)
        t1.start()
        assert edit_completed.wait(timeout=5.0)
        assert note.read_text(encoding="utf-8") == "new sample\n"

        controller1 = ChatRuntimeController(store=ChatSessionStore(tmp_path / "chat-store-1"), codex_bin="codex")
        controller1.adapters = {"s-edit": adapter1}
        controller1.close()
        release_edit.set()
        t1.join(timeout=5.0)
        assert isinstance(outcome1.get("exc"), ArkMaShutdownDetachedError), outcome1
        assert sum(1 for ev in posted_events if ev.get("type") == "user.tool_result") == 0
        assert sum(1 for ev in posted_events if ev.get("type") == "user.interrupt") == 0

        client2 = ArkMaHttpClient(
            base_url=f"http://{host}:{port}",
            api_key_env="ARK_API_KEY",
            poll_interval_seconds=0.02,
            environ={"ARK_API_KEY": "plat-edit-reattach-key"},
        )
        adapter2 = ArkMaChatAdapter(
            work_dir=work_dir,
            ark_agent_id="agent-edit-reattach",
            session_id=upstream_sid,
            environment_id="env-edit",
            timeout_sec=10.0,
            client=client2,
            self_hosted_tools=True,
            tool_receipt_dir=receipt_dir,
        )
        res2 = adapter2.reattach_turn(anchor_event_id="evt-u-edit-1", event_sink=lambda *_a: None)
        assert res2["message"] == "EDIT_DONE"
        assert exec_calls == 1
        assert sum(1 for ev in posted_events if ev.get("type") == "user.tool_result") == 1
        assert note.read_text(encoding="utf-8") == "new sample\n"

        unknown_store = _ArkMaToolReceiptStore(tmp_path / "receipts-unknown")
        unknown_store.record_started(upstream_sid, "evt-u-edit-1", "call-edit-1", tool_name="edit")
        events_store[:] = [
            {"id": "evt-u-edit-1", "type": "user.message", "content": [{"type": "text", "text": "edit note"}]},
            {
                "id": "call-edit-1",
                "type": "agent.tool_use",
                "name": "edit",
                "evaluated_permission": "allow",
                "input": {"file_path": "note.txt", "old_string": "sample", "new_string": "BAD_REPLAY"},
            },
            {
                "id": "evt-ra-edit-1",
                "type": "session.status_idle",
                "stop_reason": {"type": "requires_action", "event_ids": ["call-edit-1"]},
            },
        ]
        with pytest.raises(ArkMaClientError, match="unknown prior write outcome"):
            client2.resume_turn_events(
                session_id=upstream_sid,
                anchor_event_id="evt-u-edit-1",
                timeout_seconds=5.0,
                tool_executor=build_workspace_self_hosted_tool_executor(work_dir=work_dir),
                tool_receipt_dir=tmp_path / "receipts-unknown",
            )
        assert note.read_text(encoding="utf-8") == "new sample\n"
    finally:
        release_edit.set()
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize(
    "failure_mode",
    ["transient_oserror", "malformed_json", "entry_null", "entry_list", "entry_incomplete_completed"],
)
def test_ark_ma_reattach_fails_closed_when_completed_tool_receipt_unreadable_or_corrupt(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure_mode: str,
) -> None:
    from loopx.control_plane.turn_driver.ark_ma_http_transport import (
        ArkMaClientError,
        _ArkMaToolReceiptStore,
    )
    from loopx.control_plane.turn_driver.ark_ma_self_hosted_tools import (
        build_workspace_self_hosted_tool_executor,
    )

    work_dir = tmp_path / "workspace"
    work_dir.mkdir()
    note = work_dir / "note.txt"
    note.write_text("new sample\n", encoding="utf-8")

    upstream_sid = f"sesn-receipt-failclosed-{failure_mode}"
    receipt_dir = tmp_path / "receipts"
    store = _ArkMaToolReceiptStore(receipt_dir)
    store.record_completed(
        upstream_sid,
        "evt-u-edit-1",
        "call-edit-1",
        tool_name="edit",
        out_text="edited note.txt",
        is_error=False,
    )
    receipt_path = store._path(upstream_sid)
    original_receipt_bytes = receipt_path.read_bytes()

    posted_events: list[dict[str, Any]] = []
    events_store: list[dict[str, Any]] = [
        {"id": "evt-u-edit-1", "type": "user.message", "content": [{"type": "text", "text": "edit note"}]},
        {
            "id": "call-edit-1",
            "type": "agent.tool_use",
            "name": "edit",
            "evaluated_permission": "allow",
            "input": {"file_path": "note.txt", "old_string": "sample", "new_string": "new sample"},
        },
        {
            "id": "evt-ra-edit-1",
            "type": "session.status_idle",
            "stop_reason": {"type": "requires_action", "event_ids": ["call-edit-1"]},
        },
    ]

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            if self.path.split("?", 1)[0].endswith("/events"):
                body = json.dumps({"data": list(events_store)}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or "0")
            payload = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            if self.path.split("?", 1)[0].endswith("/events"):
                sent = payload.get("events") or []
                posted_events.extend(sent)
                events_store.extend(
                    [
                        {"id": "evt-tr-1", "type": "user.tool_result", "tool_use_id": "call-edit-1"},
                        {
                            "id": "evt-am-1",
                            "type": "agent.message",
                            "content": [{"type": "text", "text": "REPLAYED_OK"}],
                        },
                        {"id": "evt-idle-done", "type": "session.status_idle", "stop_reason": {"type": "end_turn"}},
                    ]
                )
                body = json.dumps({"data": [{"id": "evt-tr-1"}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    host, port = server.server_address
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        real_executor = build_workspace_self_hosted_tool_executor(work_dir=work_dir)
        exec_calls = 0

        def _counting_executor(ev: dict[str, Any], rem: float | None) -> tuple[str, bool]:
            nonlocal exec_calls
            exec_calls += 1
            return real_executor(ev, rem)

        client = ArkMaHttpClient(
            base_url=f"http://{host}:{port}",
            api_key_env="ARK_API_KEY",
            poll_interval_seconds=0.02,
            environ={"ARK_API_KEY": "plat-receipt-failclosed-key"},
        )
        if failure_mode == "transient_oserror":
            orig_read_text = Path.read_text
            injected = {"done": False}

            def _flaky_read_text(self_path: Path, *args: Any, **kwargs: Any) -> str:
                if self_path == receipt_path and not injected["done"]:
                    injected["done"] = True
                    raise OSError("transient read error")
                return orig_read_text(self_path, *args, **kwargs)

            monkeypatch.setattr(Path, "read_text", _flaky_read_text)
            with pytest.raises(ArkMaClientError, match="Failed to read Ark MA tool receipt journal"):
                client.resume_turn_events(
                    session_id=upstream_sid,
                    anchor_event_id="evt-u-edit-1",
                    timeout_seconds=5.0,
                    tool_executor=_counting_executor,
                    tool_receipt_dir=receipt_dir,
                )
            assert exec_calls == 0
            assert note.read_text(encoding="utf-8") == "new sample\n"
            assert receipt_path.read_bytes() == original_receipt_bytes
            assert not posted_events

            # Once readable again, reattach replays the completed receipt without re-running edit.
            adapter = ArkMaChatAdapter(
                work_dir=work_dir,
                ark_agent_id="agent-receipt-failclosed",
                session_id=upstream_sid,
                environment_id="env-edit",
                timeout_sec=10.0,
                client=client,
                self_hosted_tools=True,
                tool_receipt_dir=receipt_dir,
            )
            res = adapter.reattach_turn(anchor_event_id="evt-u-edit-1", event_sink=lambda *_a: None)
            assert res["message"] == "REPLAYED_OK"
            assert exec_calls == 0
            assert note.read_text(encoding="utf-8") == "new sample\n"
            assert sum(1 for ev in posted_events if ev.get("type") == "user.tool_result") == 1
        elif failure_mode == "malformed_json":
            receipt_path.write_text("{", encoding="utf-8")
            with pytest.raises(ArkMaClientError, match="Malformed Ark MA tool receipt journal"):
                client.resume_turn_events(
                    session_id=upstream_sid,
                    anchor_event_id="evt-u-edit-1",
                    timeout_seconds=5.0,
                    tool_executor=_counting_executor,
                    tool_receipt_dir=receipt_dir,
                )
            assert exec_calls == 0
            assert note.read_text(encoding="utf-8") == "new sample\n"
            assert receipt_path.read_text(encoding="utf-8") == "{"
            assert not posted_events
        else:
            entry_key = _ArkMaToolReceiptStore._key(upstream_sid, "evt-u-edit-1", "call-edit-1")
            corrupt_value: Any = (
                None
                if failure_mode == "entry_null"
                else []
                if failure_mode == "entry_list"
                else {"status": "completed"}
            )
            corrupt_payload = json.dumps({"schema_version": 1, "entries": {entry_key: corrupt_value}})
            receipt_path.write_text(corrupt_payload, encoding="utf-8")
            expected_match = (
                "unknown prior write outcome"
                if failure_mode == "entry_incomplete_completed"
                else "Malformed Ark MA tool receipt entry"
            )
            with pytest.raises(ArkMaClientError, match=expected_match):
                client.resume_turn_events(
                    session_id=upstream_sid,
                    anchor_event_id="evt-u-edit-1",
                    timeout_seconds=5.0,
                    tool_executor=_counting_executor,
                    tool_receipt_dir=receipt_dir,
                )
            assert exec_calls == 0
            assert note.read_text(encoding="utf-8") == "new sample\n"
            assert receipt_path.read_text(encoding="utf-8") == corrupt_payload
            assert not posted_events
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("complete_on_poll", [1, 3], ids=["first-poll", "delayed-third-poll"])
@pytest.mark.parametrize("order", ["descending", "ascending"])
def test_ark_ma_reattach_truncates_at_first_non_action_terminal_excluding_later_turns(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    complete_on_poll: int,
    order: str,
) -> None:
    """Reattach must stop at turn 2's end_turn and exclude turn 3 events on the same page."""
    from loopx.capabilities.native_chat.steward_managed_mode import (
        registered_managed_session_identity,
    )
    from loopx.file_lock import (
        _lock_id,
        lock_holder_host_label,
        lock_holder_machine_id,
        lock_holder_path,
    )

    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    project_root = tmp_path / "repo"
    project_root.mkdir()
    registry_path = tmp_path / "registry.json"
    goal_id = f"goal-trunc-{complete_on_poll}-{order}"
    agent_id = "worker-trunc"
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "runtime_root": str(runtime_root),
                "goals": [
                    {
                        "id": goal_id,
                        "goal_instance_id": "ginst-trunc-0001",
                        "name": "Reattach Turn Truncation Test",
                        "repo": str(project_root.resolve()),
                        "status": "active",
                        "registered_agents": [agent_id],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    identity = registered_managed_session_identity(
        registry_path=registry_path,
        goal_id=goal_id,
        agent_id=agent_id,
        workspace=project_root,
    )
    upstream_sid = f"sid-trunc-{complete_on_poll}-{order}"
    poll_state = {"event_polls": 0, "user_posts": 0}

    turn1_asc = [
        {"id": "evt-u-1", "type": "user.message", "created_at": "2026-12-17T10:00:01Z", "content": [{"type": "text", "text": "question one"}]},
        {"id": "evt-msg-1", "type": "agent.message", "created_at": "2026-12-17T10:00:02Z", "content": [{"type": "text", "text": "ANSWER_ONE"}]},
        {"id": "evt-idle-1", "type": "session.status_idle", "created_at": "2026-12-17T10:00:03Z", "stop_reason": {"type": "end_turn"}},
    ]
    turn2_anchor = {"id": "evt-u-2", "type": "user.message", "created_at": "2026-12-17T10:00:10Z", "content": [{"type": "text", "text": "question two"}]}
    turn2_rest_asc = [
        {"id": "evt-msg-2", "type": "agent.message", "created_at": "2026-12-17T10:00:11Z", "content": [{"type": "text", "text": "ANSWER_TWO"}]},
        {"id": "evt-idle-2", "type": "session.status_idle", "created_at": "2026-12-17T10:00:12Z", "stop_reason": {"type": "end_turn"}},
    ]
    turn3_asc = [
        {"id": "evt-u-3", "type": "user.message", "created_at": "2026-12-17T10:00:20Z", "content": [{"type": "text", "text": "third"}]},
        {"id": "evt-msg-3", "type": "agent.message", "created_at": "2026-12-17T10:00:21Z", "content": [{"type": "text", "text": "THIRD"}]},
        {"id": "evt-idle-3", "type": "session.status_idle", "created_at": "2026-12-17T10:00:22Z", "stop_reason": {"type": "end_turn"}},
    ]

    class _MultiTurnHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def _send(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path.endswith("/events"):
                poll_state["event_polls"] += 1
                if poll_state["event_polls"] >= complete_on_poll:
                    chron = [*turn1_asc, turn2_anchor, *turn2_rest_asc, *turn3_asc]
                else:
                    chron = [*turn1_asc, turn2_anchor]
                data = list(reversed(chron)) if order == "descending" else chron
                self._send(200, {"data": data, "has_more": False})
                return
            status = "idle" if poll_state["event_polls"] >= complete_on_poll else "running"
            self._send(200, {"id": upstream_sid, "status": status})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(length) if length else b"{}"
            if b"user.message" in raw:
                poll_state["user_posts"] += 1
            self._send(200, {"data": []})

    server = ThreadingHTTPServer(("127.0.0.1", 0), _MultiTurnHandler)
    port = server.server_address[1]
    base_url = f"http://127.0.0.1:{port}/api/v3"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        cfg_path = machine_configuration_store_path(runtime_root)
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(
            json.dumps(
                {
                    "schema_version": "loopx_machine_configuration_v0",
                    "namespaces": {
                        ARK_MANAGED_AGENT_NAMESPACE: {
                            "schema_version": ARK_MANAGED_AGENT_SCHEMA,
                            "agent_bindings": {
                                agent_id: {
                                    "ark_agent_id": "ark-agent-trunc",
                                    "use_model_auth": False,
                                }
                            },
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setenv("LOOPX_ARK_MA_BASE_URL", base_url)
        monkeypatch.setenv("ARK_API_KEY", "platform-base-key")
        monkeypatch.delenv("LOOPX_ARK_MA_AGENT_ID", raising=False)
        monkeypatch.delenv("LOOPX_ARK_MA_CLI", raising=False)

        store = ChatSessionStore(runtime_root)
        session = store.create_session(
            goal_id=goal_id,
            goal_instance_id=identity["goal_instance_id"],
            managed_agent_id=agent_id,
            managed_workspace_path=str(project_root.resolve()),
            agent_id=ARK_MA_CHAT_AGENT_ID,
            executor_endpoint_id=ARK_MA_CHAT_AGENT_ID,
            adapter_kind=ARK_MA_CHAT_ADAPTER_KIND,
            upstream_thread_id=upstream_sid,
            upstream_mode="default",
            channel_id=identity["channel_id"],
        )
        turn, _ = store.create_turn(
            session["session_id"],
            client_turn_id="client-trunc-2",
            message="question two",
            origin="web",
        )
        store.update_turn(
            session["session_id"],
            turn["turn_id"],
            expected_statuses={"queued", "starting", "running"},
            status="running",
            upstream_turn_id=format_ark_ma_upstream_turn_id(upstream_sid, "evt-u-2"),
        )
        lock_path = store.turn_execution_lock_path(session["session_id"], turn["turn_id"])
        holder_path = lock_holder_path(lock_path)
        holder_path.parent.mkdir(parents=True, exist_ok=True)
        holder_record: dict[str, Any] = {
            "schema_version": "loopx_file_lock_holder_v1",
            "pid": 99999999,
            "host": lock_holder_host_label(),
            "lock_id": _lock_id(lock_path),
            "agent_id": "loopx-chat",
            "operation": "execute_chat_turn",
            "policy": "single_flight",
            "acquired_at": "2026-12-17T00:00:00Z",
        }
        mid = lock_holder_machine_id()
        if mid is not None:
            holder_record["machine_id"] = mid
        holder_path.write_text(json.dumps(holder_record), encoding="utf-8")

        controller = ChatRuntimeController(
            store=store,
            registry_path=registry_path,
            codex_bin="codex",
        )
        try:
            controller.recover_exited_turn(session["session_id"], turn["turn_id"])
            deadline = time.monotonic() + 10.0
            final_turn = store.load_turn(session["session_id"], turn["turn_id"])
            while (
                time.monotonic() < deadline
                and final_turn
                and final_turn.get("status") in {"starting", "running", "completing"}
            ):
                time.sleep(0.05)
                final_turn = store.load_turn(session["session_id"], turn["turn_id"])
            assert final_turn is not None
            assert final_turn["status"] == "completed", final_turn
            assert poll_state["user_posts"] == 0
            assert (final_turn.get("response") or {}).get("message") == "ANSWER_TWO"
        finally:
            controller.close()
    finally:
        server.shutdown()
        server.server_close()


def test_ark_ma_resume_continues_past_resolved_requires_action_and_truncates_before_later_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Same-turn requires_action + user.tool_result must continue to ANSWER_TWO while excluding turn 3."""
    monkeypatch.setenv("ARK_API_KEY", "test-key")
    upstream_sid = "sid-requires-action-trunc-1"
    chronological_events = [
        {"id": "evt-u-2", "type": "user.message", "created_at": "2026-12-17T10:00:10Z", "content": [{"type": "text", "text": "question two"}]},
        {"id": "evt-tu-2", "type": "agent.tool_use", "created_at": "2026-12-17T10:00:11Z", "name": "read_file", "input": {"path": "README.md"}},
        {"id": "evt-ra-2", "type": "session.status_idle", "created_at": "2026-12-17T10:00:12Z", "stop_reason": {"type": "requires_action", "event_ids": ["evt-tu-2"]}},
        {"id": "evt-tr-2", "type": "user.tool_result", "created_at": "2026-12-17T10:00:13Z", "tool_use_id": "evt-tu-2", "content": [{"type": "text", "text": "ok"}]},
        {"id": "evt-msg-2", "type": "agent.message", "created_at": "2026-12-17T10:00:14Z", "content": [{"type": "text", "text": "ANSWER_TWO"}]},
        {"id": "evt-idle-2", "type": "session.status_idle", "created_at": "2026-12-17T10:00:15Z", "stop_reason": {"type": "end_turn"}},
        {"id": "evt-u-3", "type": "user.message", "created_at": "2026-12-17T10:00:20Z", "content": [{"type": "text", "text": "third"}]},
        {"id": "evt-tu-3", "type": "agent.tool_use", "created_at": "2026-12-17T10:00:21Z", "name": "read_file", "input": {"path": "OTHER.md"}},
        {"id": "evt-tr-3", "type": "user.tool_result", "created_at": "2026-12-17T10:00:22Z", "tool_use_id": "evt-tu-3", "content": [{"type": "text", "text": "ignored"}]},
        {"id": "evt-msg-3", "type": "agent.message", "created_at": "2026-12-17T10:00:23Z", "content": [{"type": "text", "text": "THIRD"}]},
        {"id": "evt-idle-3", "type": "session.status_idle", "created_at": "2026-12-17T10:00:24Z", "stop_reason": {"type": "end_turn"}},
    ]

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            payload = {"data": list(reversed(chronological_events)), "has_more": False}
            body = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        client = ArkMaHttpClient(
            base_url=f"http://127.0.0.1:{port}/api/v3",
            api_key_env="ARK_API_KEY",
            poll_interval_seconds=0.05,
        )
        callback_ids: list[str] = []
        events = client.resume_turn_events(
            session_id=upstream_sid,
            anchor_event_id="evt-u-2",
            timeout_seconds=5.0,
            on_event=lambda ev: callback_ids.append(str(ev.get("id") or "")),
        )
        returned_ids = [str(ev.get("id") or "") for ev in events]
        assert returned_ids == [
            "evt-u-2",
            "evt-tu-2",
            "evt-ra-2",
            "evt-tr-2",
            "evt-msg-2",
            "evt-idle-2",
        ]
        assert callback_ids == returned_ids
        from loopx.control_plane.turn_driver.ark_ma_turn_host import reduce_ark_ma_turn_events

        reduced = reduce_ark_ma_turn_events(events)
        assert reduced.assistant_text == "ANSWER_TWO"
    finally:
        server.shutdown()
        server.server_close()
@pytest.mark.parametrize("ts_mode", ["missing", "equal"])
@pytest.mark.parametrize("order", ["descending", "ascending"])
@pytest.mark.parametrize("later_turn_completed", [True, False])
@pytest.mark.parametrize("later_turn_with_tool", [False, True])
def test_ark_ma_reattach_first_turn_with_later_turn_on_same_page_without_distinct_timestamps(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    ts_mode: str,
    order: str,
    later_turn_completed: bool,
    later_turn_with_tool: bool,
) -> None:
    """First turn + later turn on the same page with absent or equal timestamps must recover ANSWER_TWO cleanly."""
    from loopx.capabilities.native_chat.steward_managed_mode import (
        registered_managed_session_identity,
    )
    from loopx.file_lock import (
        _lock_id,
        lock_holder_host_label,
        lock_holder_machine_id,
        lock_holder_path,
    )

    runtime_root = tmp_path / "runtime"
    runtime_root.mkdir()
    project_root = tmp_path / "repo"
    project_root.mkdir()
    registry_path = tmp_path / "registry.json"
    later_label = "done" if later_turn_completed else "running"
    tool_label = "tool" if later_turn_with_tool else "plain"
    goal_id = f"goal-first-later-{ts_mode}-{order}-{later_label}-{tool_label}"
    agent_id = "worker-first-later"
    registry_path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "runtime_root": str(runtime_root),
                "goals": [
                    {
                        "id": goal_id,
                        "goal_instance_id": "ginst-first-later-0001",
                        "name": "Reattach First Turn With Later Turn Test",
                        "repo": str(project_root.resolve()),
                        "status": "active",
                        "registered_agents": [agent_id],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    identity = registered_managed_session_identity(
        registry_path=registry_path,
        goal_id=goal_id,
        agent_id=agent_id,
        workspace=project_root,
    )
    upstream_sid = f"sid-first-later-{ts_mode}-{order}-{later_label}-{tool_label}"
    poll_state = {"event_polls": 0, "user_posts": 0}

    def _stamp(item: dict[str, Any]) -> dict[str, Any]:
        if ts_mode == "equal":
            return {**item, "created_at": "2026-12-17T10:00:10Z"}
        return dict(item)

    # No prior turn 1: evt-u-2 is the very first turn, followed on the same page by turn 3.
    chron = [
        _stamp({"id": "evt-u-2", "type": "user.message", "content": [{"type": "text", "text": "question two"}]}),
        _stamp({"id": "evt-msg-2", "type": "agent.message", "content": [{"type": "text", "text": "ANSWER_TWO"}]}),
        _stamp({"id": "evt-idle-2", "type": "session.status_idle", "stop_reason": {"type": "end_turn"}}),
        _stamp({"id": "evt-u-3", "type": "user.message", "content": [{"type": "text", "text": "third"}]}),
        _stamp({"id": "evt-msg-3", "type": "agent.message", "content": [{"type": "text", "text": "THIRD"}]}),
    ]
    if later_turn_with_tool:
        chron.extend(
            [
                _stamp(
                    {
                        "id": "evt-tool-3",
                        "type": "agent.custom_tool_use",
                        "name": "bash",
                        "input": {"command": "echo hi"},
                    }
                ),
                _stamp(
                    {
                        "id": "evt-req-3",
                        "type": "session.status_idle",
                        "stop_reason": {"type": "requires_action", "event_ids": ["evt-tool-3"]},
                    }
                ),
                _stamp(
                    {
                        "id": "evt-res-3",
                        "type": "user.tool_result",
                        "custom_tool_use_id": "evt-tool-3",
                        "content": [{"type": "text", "text": "hi"}],
                    }
                ),
            ]
        )
    if later_turn_completed:
        chron.append(_stamp({"id": "evt-idle-3", "type": "session.status_idle", "stop_reason": {"type": "end_turn"}}))

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def _send(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            path = self.path.split("?", 1)[0]
            if path.endswith("/events"):
                poll_state["event_polls"] += 1
                data = list(reversed(chron)) if order == "descending" else list(chron)
                self._send(200, {"data": data, "has_more": False})
                return
            session_status = "idle" if later_turn_completed else "running"
            self._send(200, {"id": upstream_sid, "status": session_status})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(length) if length else b"{}"
            if b"user.message" in raw:
                poll_state["user_posts"] += 1
            self._send(200, {"data": []})

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    base_url = f"http://127.0.0.1:{port}/api/v3"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        cfg_path = machine_configuration_store_path(runtime_root)
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(
            json.dumps(
                {
                    "schema_version": "loopx_machine_configuration_v0",
                    "namespaces": {
                        ARK_MANAGED_AGENT_NAMESPACE: {
                            "schema_version": ARK_MANAGED_AGENT_SCHEMA,
                            "agent_bindings": {
                                agent_id: {
                                    "ark_agent_id": "ark-agent-first-later",
                                    "use_model_auth": False,
                                }
                            },
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        monkeypatch.setenv("LOOPX_ARK_MA_BASE_URL", base_url)
        monkeypatch.setenv("ARK_API_KEY", "platform-base-key")
        monkeypatch.delenv("LOOPX_ARK_MA_AGENT_ID", raising=False)
        monkeypatch.delenv("LOOPX_ARK_MA_CLI", raising=False)

        store = ChatSessionStore(runtime_root)
        session = store.create_session(
            goal_id=goal_id,
            goal_instance_id=identity["goal_instance_id"],
            managed_agent_id=agent_id,
            managed_workspace_path=str(project_root.resolve()),
            agent_id=ARK_MA_CHAT_AGENT_ID,
            executor_endpoint_id=ARK_MA_CHAT_AGENT_ID,
            adapter_kind=ARK_MA_CHAT_ADAPTER_KIND,
            upstream_thread_id=upstream_sid,
            upstream_mode="default",
            channel_id=identity["channel_id"],
        )
        turn, _ = store.create_turn(
            session["session_id"],
            client_turn_id="client-first-later-2",
            message="question two",
            origin="web",
        )
        store.update_turn(
            session["session_id"],
            turn["turn_id"],
            expected_statuses={"queued", "starting", "running"},
            status="running",
            upstream_turn_id=format_ark_ma_upstream_turn_id(upstream_sid, "evt-u-2"),
        )
        lock_path = store.turn_execution_lock_path(session["session_id"], turn["turn_id"])
        holder_path = lock_holder_path(lock_path)
        holder_path.parent.mkdir(parents=True, exist_ok=True)
        holder_record: dict[str, Any] = {
            "schema_version": "loopx_file_lock_holder_v1",
            "pid": 99999999,
            "host": lock_holder_host_label(),
            "lock_id": _lock_id(lock_path),
            "agent_id": "loopx-chat",
            "operation": "execute_chat_turn",
            "policy": "single_flight",
            "acquired_at": "2026-12-17T00:00:00Z",
        }
        mid = lock_holder_machine_id()
        if mid is not None:
            holder_record["machine_id"] = mid
        holder_path.write_text(json.dumps(holder_record), encoding="utf-8")

        controller = ChatRuntimeController(
            store=store,
            registry_path=registry_path,
            codex_bin="codex",
        )
        try:
            controller.recover_exited_turn(session["session_id"], turn["turn_id"])
            deadline = time.monotonic() + 10.0
            final_turn = store.load_turn(session["session_id"], turn["turn_id"])
            while (
                time.monotonic() < deadline
                and final_turn
                and final_turn.get("status") in {"starting", "running", "completing"}
            ):
                time.sleep(0.05)
                final_turn = store.load_turn(session["session_id"], turn["turn_id"])
            assert final_turn is not None
            assert final_turn["status"] == "completed", final_turn
            assert poll_state["user_posts"] == 0
            assert (final_turn.get("response") or {}).get("message") == "ANSWER_TWO"
        finally:
            controller.close()
    finally:
        server.shutdown()
        server.server_close()
