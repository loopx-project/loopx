from __future__ import annotations

from contextlib import nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
from typing import Any

import pytest

from loopx.capabilities.native_chat.steward_managed_mode import (
    MANAGED_SESSION_EXECUTOR_HOSTS,
    managed_session_host_for_session,
)
from loopx.chat.ark_ma_chat_adapter import (
    ARK_MA_CHAT_ADAPTER_KIND,
    ARK_MA_CHAT_AGENT_ID,
    ArkMaChatAdapter,
    ark_ma_chat_readiness,
)
from loopx.chat.endpoint_catalog import ark_ma_chat_capability
from loopx.chat.agent import CodexChatAgentError, CodexChatTimeoutError
from loopx.control_plane.effect_runtime import effect_runtime_result
from loopx.control_plane.turn_driver.ark_ma_turn_host import (
    ArkMaClientError,
    ArkMaHttpClient,
    resolve_ark_ma_client_from_env,
)


class _FakeMaServerState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.created_sessions: list[dict[str, Any]] = []
        self.received_headers: list[dict[str, str]] = []
        self.events_by_session: dict[str, list[dict[str, Any]]] = {}
        self.session_status: dict[str, str] = {}
        self.turn_counter = 0
        self.fail_next_post_status: int | None = None
        self.fail_next_post_body: str = ""
        self.drop_next_events_get: bool = False
        self.emit_error_on_next_turn: bool = False
        self.emit_compaction_on_next_turn: bool = False


def _start_fake_ma_server(state: _FakeMaServerState) -> tuple[ThreadingHTTPServer, str]:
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
            parts = [p for p in path.split("/") if p]
            if len(parts) == 4 and parts[:3] == ["api", "v3", "sessions"]:
                sid = parts[3]
                with state.lock:
                    status = state.session_status.get(sid, "idle")
                self._send_json(200, {"id": sid, "status": status})
                return
            if len(parts) == 5 and parts[:3] == ["api", "v3", "sessions"] and parts[4] == "events":
                sid = parts[3]
                from urllib.parse import parse_qs, urlparse

                qs = parse_qs(urlparse(self.path).query)
                with state.lock:
                    if state.drop_next_events_get:
                        state.drop_next_events_get = False
                        self.send_response(200)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", "1024")
                        self.end_headers()
                        self.wfile.write(b'{"data":[')
                        self.wfile.flush()
                        return
                    events = list(state.events_by_session.get(sid, []))
                if qs.get("order", ["asc"])[0] == "desc":
                    events = list(reversed(events))
                limit = int(qs.get("limit", ["100"])[0])
                offset = int(qs.get("page", ["0"])[0])
                page_slice = events[offset : offset + limit]
                next_page = str(offset + limit) if offset + limit < len(events) else None
                self._send_json(200, {"data": page_slice, "next_page": next_page})
                return
            self._send_json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(length).decode("utf-8") if length else "{}"
            payload = json.loads(raw)
            headers = {k.lower(): v for k, v in self.headers.items()}
            path = self.path.split("?", 1)[0]
            parts = [p for p in path.split("/") if p]
            if parts == ["api", "v3", "sessions"]:
                with state.lock:
                    sid = f"sesn-fake-{len(state.created_sessions) + 1}"
                    state.created_sessions.append(payload)
                    state.events_by_session[sid] = []
                    state.session_status[sid] = "idle"
                self._send_json(200, {"id": sid, "status": "idle"})
                return
            if len(parts) == 5 and parts[:3] == ["api", "v3", "sessions"] and parts[4] == "events":
                sid = parts[3]
                with state.lock:
                    state.received_headers.append(headers)
                    if state.fail_next_post_status is not None:
                        code = state.fail_next_post_status
                        body = state.fail_next_post_body
                        state.fail_next_post_status = None
                        state.fail_next_post_body = ""
                        self.send_response(code)
                        self.send_header("Content-Type", "text/plain")
                        self.end_headers()
                        self.wfile.write(body.encode("utf-8"))
                        return
                    state.turn_counter += 1
                    tnum = state.turn_counter
                    user_ev_id = f"sevt-user-{tnum}"
                    user_text = payload["events"][0]["content"][0]["text"]
                    turn_events: list[dict[str, Any]] = [
                        {"id": user_ev_id, "type": "user.message", "content": [{"type": "text", "text": user_text}]},
                        {"id": f"sevt-start-{tnum}", "type": "span.model_request_start"},
                    ]
                    if state.emit_compaction_on_next_turn:
                        state.emit_compaction_on_next_turn = False
                        turn_events.append({"id": f"sevt-compact-{tnum}", "type": "session.context_compaction"})
                    if state.emit_error_on_next_turn:
                        state.emit_error_on_next_turn = False
                        turn_events.append(
                            {
                                "id": f"sevt-err-{tnum}",
                                "type": "session.error",
                                "error": {"type": "provider_error", "message": "upstream model failure"},
                            }
                        )
                    else:
                        turn_events.extend(
                            [
                                {"id": f"sevt-tool-{tnum}", "type": "agent.tool_use", "name": "bash"},
                                {
                                    "id": f"sevt-msg-{tnum}",
                                    "type": "agent.message",
                                    "session_thread_id": f"sthr-{sid}",
                                    "turn_id": f"turn-{tnum}",
                                    "content": [{"type": "text", "text": f"reply-{tnum}: {user_text[:40]}"}],
                                },
                                {
                                    "id": f"sevt-end-{tnum}",
                                    "type": "span.model_request_end",
                                    "provider": "byok-provider",
                                    "model_id": "test-model-v1",
                                    "model_usage": {
                                        "input_tokens": 1000 * tnum,
                                        "output_tokens": 120,
                                        "cache_read_input_tokens": 600 * (tnum - 1),
                                        "cache_creation_input_tokens": 0,
                                    },
                                },
                                {
                                    "id": f"sevt-idle-{tnum}",
                                    "type": "session.status_idle",
                                    "stop_reason": {"type": "end_turn"},
                                },
                            ]
                        )
                    state.events_by_session.setdefault(sid, []).extend(turn_events)
                    state.session_status[sid] = "idle"
                self._send_json(200, {"data": [{"id": user_ev_id, "type": "user.message"}]})
                return
            self._send_json(404, {"error": "not found"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    return server, f"http://{host}:{port}"


def test_ark_ma_readiness_is_default_off_and_supports_http_byok() -> None:
    off = ark_ma_chat_readiness({})
    assert off["available"] is False
    assert off["unavailable_reason"] == "ark_ma_not_configured"

    missing_byok = ark_ma_chat_readiness(
        {
            "LOOPX_ARK_MA_AGENT_ID": "agent-demo",
            "LOOPX_ARK_MA_BASE_URL": "https://example.invalid",
            "ARK_API_KEY": "platform-secret-123456",
            "LOOPX_ARK_MA_MODEL_AUTH_ENV": "MODEL_SECRET_TOKEN",
        }
    )
    assert missing_byok["available"] is False
    assert missing_byok["unavailable_reason"] == "api_key_not_set"
    assert missing_byok["environment_variable"] == "MODEL_SECRET_TOKEN"

    ready = ark_ma_chat_readiness(
        {
            "LOOPX_ARK_MA_AGENT_ID": "agent-demo",
            "LOOPX_ARK_MA_BASE_URL": "https://example.invalid",
            "ARK_API_KEY": "platform-secret-123456",
            "LOOPX_ARK_MA_MODEL_AUTH_ENV": "MODEL_SECRET_TOKEN",
            "MODEL_SECRET_TOKEN": "byok-secret-987654",
        }
    )
    assert ready["available"] is True
    assert ready["transport"] == "http"

    client = resolve_ark_ma_client_from_env(
        environ={
            "LOOPX_ARK_MA_BASE_URL": "https://example.invalid",
            "ARK_API_KEY": "platform-secret-123456",
            "LOOPX_ARK_MA_MODEL_AUTH_ENV": "MODEL_SECRET_TOKEN",
            "MODEL_SECRET_TOKEN": "byok-secret-987654",
        }
    )
    assert isinstance(client, ArkMaHttpClient)


def test_ark_ma_http_client_and_chat_adapter_two_turns_byok_headers_and_redaction(tmp_path: Path) -> None:
    state = _FakeMaServerState()
    server, base_url = _start_fake_ma_server(state)
    try:
        env = {
            "LOOPX_ARK_MA_AGENT_ID": "agent-test-001",
            "LOOPX_ARK_MA_ENVIRONMENT_ID": "env-test-001",
            "LOOPX_ARK_MA_BASE_URL": base_url,
            "ARK_API_KEY": "dummy-plat-key-abcdef",
            "LOOPX_ARK_MA_MODEL_AUTH_ENV": "TEST_BYOK_TOKEN",
            "TEST_BYOK_TOKEN": "dummy-byok-token-xyz123",
        }
        client = ArkMaHttpClient(
            base_url=base_url,
            api_key_env="ARK_API_KEY",
            model_auth_env="TEST_BYOK_TOKEN",
            poll_interval_seconds=0.05,
            environ=env,
        )
        adapter = ArkMaChatAdapter.start(
            work_dir=tmp_path,
            context_summary="Test goal",
            client=client,
            environ=env,
        )
        assert adapter.upstream_thread_id == "sesn-fake-1"
        assert adapter.healthcheck() is True

        seen_events: list[tuple[str, dict[str, Any]]] = []
        seen_usage: list[dict[str, Any]] = []
        resp1 = adapter.start_turn(
            "first question",
            lambda kind, payload: seen_events.append((kind, payload)),
            on_usage=seen_usage.append,
        )
        assert "reply-1:" in str(resp1.get("message") or "")
        assert any(k == "agent.phase" and p.get("phase") == "tool_use" for k, p in seen_events)
        assert any(k == "answer.final" for k, _ in seen_events)
        assert seen_usage[-1]["model"] == "test-model-v1"
        assert seen_usage[-1]["input_tokens"] == 1000
        assert adapter.current_model_id == "test-model-v1"

        # Verify per-request BYOK header & beta header were sent
        sent_headers = state.received_headers[0]
        assert sent_headers["authorization"] == "Bearer dummy-plat-key-abcdef"
        assert sent_headers["x-ark-beta"] == "agentic-2026-06-01"
        assert sent_headers["x-user-model-header-authorization"] == "Bearer dummy-byok-token-xyz123"
        assert sent_headers["x-client-request-id"] == sent_headers["x-request-id"]

        # Turn 2 with compaction signal: must not replay Turn 1 assistant text, must rotate context_generation
        gen_before = adapter.context_generation
        state.emit_compaction_on_next_turn = True
        resp2 = adapter.start_turn("second question", None, on_usage=seen_usage.append)
        assert "reply-2:" in str(resp2.get("message") or "")
        assert "reply-1:" not in str(resp2.get("message") or "")
        assert adapter.last_compaction_observed is True
        assert adapter.context_generation != gen_before
        assert seen_usage[-1]["cache_tokens"] == 600

        # Transient truncated GET (IncompleteRead) on /events must retry and succeed transparently
        state.drop_next_events_get = True
        resp3 = adapter.start_turn("third question after drop", None)
        assert "reply-3:" in str(resp3.get("message") or "")

        # Error turn must fail closed
        state.emit_error_on_next_turn = True
        with pytest.raises(CodexChatAgentError) as exc_info:
            adapter.start_turn("trigger error", None)
        assert exc_info.value.error_code == "ark_ma_session_error"

        # Upstream HTTP error echoing secret must be redacted
        state.fail_next_post_status = 401
        state.fail_next_post_body = "invalid credential: dummy-byok-token-xyz123"
        with pytest.raises(ArkMaClientError) as http_exc:
            client.send_turn_events(session_id="sesn-fake-1", text="hi", timeout_seconds=5.0)
        assert "dummy-byok-token-xyz123" not in str(http_exc.value)
        assert "[REDACTED]" in str(http_exc.value)

        # Expired deadline fails with timeout
        with pytest.raises(CodexChatTimeoutError):
            adapter.timeout_sec = -1.0
            adapter.start_turn("expired", None)
        adapter.close_session()
        assert adapter.healthcheck() is False
    finally:
        server.shutdown()
        server.server_close()


def test_ark_ma_native_task_policy_and_ts_control_plane_authority(tmp_path: Path) -> None:
    state = _FakeMaServerState()
    server, base_url = _start_fake_ma_server(state)
    try:
        env = {
            "LOOPX_ARK_MA_AGENT_ID": "agent-test-002",
            "LOOPX_ARK_MA_BASE_URL": base_url,
            "ARK_API_KEY": "plat-key-secret-abcdef",
        }
        client = ArkMaHttpClient(base_url=base_url, poll_interval_seconds=0.05, environ=env)
        adapter = ArkMaChatAdapter.start(work_dir=tmp_path, client=client, environ=env)
        adapter._launch_guard = lambda: nullcontext()

        # Rejects Codex local sandbox policy claims fail-closed
        with pytest.raises(ValueError, match="remote_managed_sandbox"):
            adapter.start_native_task_turn(
                "run task",
                None,
                {"type": "workspaceWrite", "writableRoots": [str(tmp_path)]},
            )

        # Accepts canonical remote_managed_sandbox policy
        policy = effect_runtime_result(
            "collaboration.session.managed_turn.sandbox_policy",
            {
                "host": "ark-managed-agent",
                "actor": {
                    "schema_version": "loopx_managed_session_actor_v0",
                    "goal_id": "demo-goal",
                    "agent_id": "demo-agent",
                    "workspace_path": str(tmp_path),
                },
                "authority": {
                    "should_run": True,
                    "normal_delivery_allowed": True,
                    "_work_identity": {
                        "goal_id": "demo-goal",
                        "agent_id": "demo-agent",
                        "todo_id": "todo_1",
                    },
                    "execution_preparation": {
                        "todo_id": "todo_1",
                        "agent_id": "demo-agent",
                        "state": "ready",
                        "delivery_allowed": True,
                    },
                    "goal_boundary": {"write_scope": ["**"]},
                },
                "validation": {
                    "todo_id": "todo_1",
                    "state": "ready",
                    "reason": "ok",
                    "source": "declared",
                    "canonical_done": False,
                    "effects": [],
                },
                "task_lease": {
                    "schema_version": "task_lease_v0",
                    "status": "active",
                    "goal_id": "demo-goal",
                    "todo_id": "todo_1",
                    "owner": "demo-agent",
                    "version": 1,
                    "write_scopes": ["**"],
                },
            },
        )
        assert policy["type"] == "remote_managed_sandbox"
        assert policy["admittedWriteScope"] == "workspace_write"

        observed_usage: list[dict[str, Any]] = []
        resp = adapter.start_native_task_turn(
            "execute governed task",
            None,
            policy,
            on_usage_observed=observed_usage.append,
        )
        assert "reply-1:" in str(resp.get("message") or "")
        assert len(observed_usage) == 1
        assert observed_usage[0]["provider"] == "ark-managed-agent"
        assert observed_usage[0]["model"] == "test-model-v1"

        assert MANAGED_SESSION_EXECUTOR_HOSTS[ARK_MA_CHAT_AGENT_ID] == "ark-managed-agent"
        assert (
            managed_session_host_for_session(
                {
                    "agent_id": ARK_MA_CHAT_AGENT_ID,
                    "executor_endpoint_id": ARK_MA_CHAT_AGENT_ID,
                    "adapter_kind": ARK_MA_CHAT_ADAPTER_KIND,
                }
            )
            == "ark-managed-agent"
        )
        cap = ark_ma_chat_capability()
        assert cap["agent_id"] == ARK_MA_CHAT_AGENT_ID
        assert cap["adapter_kind"] == ARK_MA_CHAT_ADAPTER_KIND
        assert cap["trust_scope"] == "remote_sandbox"
    finally:
        server.shutdown()
        server.server_close()


def test_managed_inbox_steering_queues_mentions_for_ark_managed_agent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from datetime import datetime, timezone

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

    enqueued: list[dict[str, Any]] = []
    delivered_receipts: list[dict[str, Any]] = []
    recorded_bindings: list[dict[str, Any]] = []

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
        adapters: dict[str, Any] = {}
        coordination_runtime_root = tmp_path / "runtime"

        def steer_active_turn(self, **kwargs: Any) -> Any:
            raise AssertionError("steer_active_turn must not be called for ark_managed_agent")

        def enqueue_turn(self, **kwargs: Any) -> tuple[dict[str, Any], bool]:
            enqueued.append(kwargs)
            return {"turn_id": "turn-queued-1", "status": "queued"}, True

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
                    "message_id": "om_live_1",
                    "route_key": "demo-route",
                    "received_at": now,
                    "create_time": now,
                    "delivery_mode": "mention",
                    "requires_reply": True,
                    "text": "hello while busy",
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
        "upstream_turn_id": "sesn-fake:abc",
        "started_at": now,
    }
    mod.steer_running_inbox(_FakeService(), session, turn, {})
    assert len(enqueued) == 1
    assert enqueued[0]["session_id"] == "sess-1"
    assert len(recorded_bindings) == 1
    assert recorded_bindings[0]["turn_id"] == "turn-queued-1"
    assert len(delivered_receipts) == 1
    assert "队列" in delivered_receipts[0]["text"]
    assert delivered_receipts[0]["finalize_reactions"] is False


def test_ark_ma_http_client_enforces_shared_monotonic_deadline_across_pagination(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.control_plane.turn_driver import ark_ma_http_transport as transport_mod

    now = [0.0]
    observed_timeouts: list[float] = []
    post_calls: list[str] = []

    class _FakeResponse:
        def __init__(self, payload: dict[str, Any]) -> None:
            self._raw = json.dumps(payload).encode("utf-8")

        def read(self) -> bytes:
            return self._raw

        def __enter__(self) -> "_FakeResponse":
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    pages = [
        {"data": [{"id": "ev-3", "type": "agent.message"}], "next_page": "p2"},
        {"data": [{"id": "ev-2", "type": "agent.message"}], "next_page": "p3"},
        {"data": [{"id": "ev-1", "type": "agent.message"}], "next_page": None},
    ]
    page_idx = [0]

    def fake_urlopen(req: Any, timeout: float = 0.0) -> _FakeResponse:
        observed_timeouts.append(round(timeout, 2))
        if req.get_method() == "POST":
            post_calls.append(req.full_url)
            return _FakeResponse({"data": [{"id": "sevt-anchor", "type": "user.message"}]})
        now[0] += 0.45
        idx = min(page_idx[0], len(pages) - 1)
        page_idx[0] += 1
        return _FakeResponse(pages[idx])

    monkeypatch.setattr(transport_mod.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(transport_mod.urllib.request, "urlopen", fake_urlopen)

    client = ArkMaHttpClient(
        base_url="https://example.invalid",
        api_key_env="ARK_API_KEY",
        environ={"ARK_API_KEY": "plat-key-secret-abcdef"},
    )

    # Within budget: 3 pages take 1.35s total under a 2.0s deadline, with strictly decreasing budgets.
    items = client._list_session_events("sesn-1", max_pages=10, timeout_seconds=2.0)
    assert len(items) == 3
    assert observed_timeouts == [2.0, 1.55, 1.1]

    # Across-page deadline expiry: under 1.0s budget, page 1 (0.45s) + page 2 (0.45s) + page 3 (0.45s -> 1.35s)
    # must pass strictly decreasing budgets (1.0, 0.55, 0.1) and expire before any further page or POST.
    now[0] = 0.0
    page_idx[0] = 0
    observed_timeouts.clear()
    pages[2]["next_page"] = "p4"
    with pytest.raises(ArkMaClientError) as exc_info:
        client._list_session_events("sesn-1", max_pages=10, timeout_seconds=1.0)
    assert exc_info.value.failure_kind == "executor_timeout"
    assert observed_timeouts == [1.0, 0.55, 0.1]
    assert post_calls == []

    # Full send_turn_events: if initial prior_events scan consumes the entire deadline, ZERO POSTs occur.
    now[0] = 0.0
    page_idx[0] = 0
    observed_timeouts.clear()
    with pytest.raises(ArkMaClientError) as send_exc:
        client.send_turn_events(session_id="sesn-1", text="hello", timeout_seconds=0.4)
    assert send_exc.value.failure_kind == "executor_timeout"
    assert observed_timeouts == [0.4]
    assert post_calls == []


def test_ark_ma_http_client_rejects_late_terminal_response_after_deadline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.control_plane.turn_driver import ark_ma_http_transport as transport_mod

    now = [0.0]
    post_count = [0]
    poll_delay = [1.2]

    class _ChunkedResponse:
        def __init__(self, payload: dict[str, Any], *, advance: float = 0.0) -> None:
            self._raw = json.dumps(payload).encode("utf-8")
            self._done = False
            self._advance = advance

        def read(self, _n: int = -1) -> bytes:
            if self._done:
                return b""
            self._done = True
            now[0] += self._advance
            return self._raw

        def __enter__(self) -> "_ChunkedResponse":
            return self

        def __exit__(self, *_args: object) -> None:
            return None

    def fake_urlopen(req: Any, timeout: float = 0.0) -> _ChunkedResponse:
        if req.get_method() == "POST":
            post_count[0] += 1
            now[0] += 0.1
            return _ChunkedResponse({"data": [{"id": "sevt-u1", "type": "user.message"}]})
        if "limit=5&" in req.full_url:
            now[0] += 0.05
            return _ChunkedResponse({"data": [], "next_page": None})
        return _ChunkedResponse(
            {
                "data": [
                    {"id": "sevt-idle-1", "type": "session.status_idle", "stop_reason": {"type": "end_turn"}},
                    {"id": "sevt-msg-1", "type": "agent.message", "content": [{"type": "text", "text": "late"}]},
                    {"id": "sevt-u1", "type": "user.message", "content": [{"type": "text", "text": "hi"}]},
                ],
                "next_page": None,
            },
            advance=poll_delay[0],
        )

    monkeypatch.setattr(transport_mod.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(transport_mod.urllib.request, "urlopen", fake_urlopen)

    client = ArkMaHttpClient(
        base_url="https://example.invalid",
        api_key_env="ARK_API_KEY",
        poll_interval_seconds=0.01,
        environ={"ARK_API_KEY": "plat-key-secret-abcdef"},
    )

    # Late terminal body finishing at 1.35s under 1.0s budget must raise executor_timeout with exactly 1 POST.
    with pytest.raises(ArkMaClientError) as exc_info:
        client.send_turn_events(session_id="sesn-1", text="hi", timeout_seconds=1.0)
    assert exc_info.value.failure_kind == "executor_timeout"
    assert post_count[0] == 1

    # Timely completion (0.3s total under 1.0s budget) succeeds with exactly 1 POST.
    now[0] = 0.0
    post_count[0] = 0
    poll_delay[0] = 0.15
    events = client.send_turn_events(session_id="sesn-1", text="hi", timeout_seconds=1.0)
    assert post_count[0] == 1
    assert any(ev.get("type") == "agent.message" for ev in events)


def test_ark_ma_http_client_ignores_prior_history_when_post_omits_anchor_id() -> None:
    prior_history = [
        {"id": "ev-old-1", "type": "user.message", "content": [{"type": "text", "text": "old-1"}]},
        {"id": "ev-old-2", "type": "agent.message", "content": [{"type": "text", "text": "OLD_REPLY"}]},
        {"id": "ev-old-3", "type": "session.status_idle", "stop_reason": {"type": "end_turn"}},
        {"id": "ev-old-4", "type": "span.model_request_start"},
        {"id": "ev-old-5", "type": "span.model_request_end"},
        {"id": "ev-old-6", "type": "session.usage"},
        {"id": "ev-old-7", "type": "agent.tool_use", "name": "bash"},
        {"id": "ev-old-8", "type": "agent.tool_result"},
        {"id": "ev-old-9", "type": "session.status_idle", "stop_reason": {"type": "end_turn"}},
    ]
    all_events = list(prior_history)
    poll_count = [0]
    omit_post_id = [True]

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def _json(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802
            from urllib.parse import parse_qs, urlparse

            parsed = urlparse(self.path)
            parts = [p for p in parsed.path.split("/") if p]
            if len(parts) == 4 and parts[:3] == ["api", "v3", "sessions"]:
                self._json(200, {"id": parts[3], "status": "running" if poll_count[0] < 2 else "idle"})
                return
            if len(parts) == 5 and parts[:3] == ["api", "v3", "sessions"] and parts[4] == "events":
                qs = parse_qs(parsed.query)
                limit = int(qs.get("limit", ["50"])[0])
                if limit > 5:
                    poll_count[0] += 1
                    if poll_count[0] == 2:
                        seq = len(all_events)
                        all_events.extend(
                            [
                                {"id": f"ev-new-msg-{seq}", "type": "agent.message", "content": [{"type": "text", "text": "NEW_TURN_REPLY"}]},
                                {"id": f"ev-new-idle-{seq}", "type": "session.status_idle", "stop_reason": {"type": "end_turn"}},
                            ]
                        )
                data = list(reversed(all_events)) if qs.get("order", ["asc"])[0] == "desc" else list(all_events)
                self._json(200, {"data": data[:limit], "next_page": None})
                return
            self._json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or "0")
            payload = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            uid = f"ev-new-u-{len(all_events)}"
            all_events.append({"id": uid, "type": "user.message", "content": payload["events"][0]["content"]})
            if omit_post_id[0]:
                self._json(200, {"data": []})
            else:
                self._json(200, {"data": [{"id": uid, "type": "user.message"}]})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    try:
        client = ArkMaHttpClient(
            base_url=f"http://{host}:{port}",
            api_key_env="ARK_API_KEY",
            poll_interval_seconds=0.02,
            environ={"ARK_API_KEY": "plat-key-secret-abcdef"},
        )
        # Case 1: POST omits anchor id with 9 prior events -> poll 1 has only user.message + 9 old events;
        # must NOT return OLD_REPLY / old terminal event, must wait for poll 2's NEW_TURN_REPLY.
        events = client.send_turn_events(session_id="sesn-hist", text="new question", timeout_seconds=5.0)
        texts = [
            block.get("text", "")
            for ev in events
            if ev.get("type") == "agent.message"
            for block in (ev.get("content") or [])
        ]
        assert texts == ["NEW_TURN_REPLY"]
        assert poll_count[0] >= 2

        # Case 2: POST provides anchor id -> also returns only the new turn's reply.
        omit_post_id[0] = False
        poll_count[0] = 0
        events2 = client.send_turn_events(session_id="sesn-hist", text="anchored question", timeout_seconds=5.0)
        texts2 = [
            block.get("text", "")
            for ev in events2
            if ev.get("type") == "agent.message"
            for block in (ev.get("content") or [])
        ]
        assert texts2 == ["NEW_TURN_REPLY"]
    finally:
        server.shutdown()
        server.server_close()


def test_ark_ma_http_client_aborts_slow_streaming_body_at_wall_deadline() -> None:
    import time
    from urllib.parse import parse_qs, urlparse

    post_count = [0]
    slow_body = json.dumps(
        {
            "data": [
                {"id": "sevt-idle-1", "type": "session.status_idle", "stop_reason": {"type": "end_turn"}},
                {"id": "sevt-msg-1", "type": "agent.message", "content": [{"type": "text", "text": "slow"}]},
                {"id": "sevt-u-1", "type": "user.message", "content": [{"type": "text", "text": "hi"}]},
            ],
            "next_page": None,
        }
    ).encode("utf-8")

    class SlowDripHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            qs = parse_qs(urlparse(self.path).query)
            limit = int(qs.get("limit", ["50"])[0])
            if limit <= 5:
                body = json.dumps({"data": [], "next_page": None}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(slow_body)))
            self.end_headers()
            # Drip bytes over ~1.4s total so per-chunk recv is short but total exceeds 0.45s deadline.
            step = max(1, len(slow_body) // 7)
            for idx in range(0, len(slow_body), step):
                try:
                    self.wfile.write(slow_body[idx : idx + step])
                    self.wfile.flush()
                except OSError:
                    return
                time.sleep(0.2)

        def do_POST(self) -> None:  # noqa: N802
            post_count[0] += 1
            length = int(self.headers.get("Content-Length") or "0")
            if length:
                self.rfile.read(length)
            body = json.dumps({"data": [{"id": "sevt-u-1", "type": "user.message"}]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), SlowDripHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    try:
        client = ArkMaHttpClient(
            base_url=f"http://{host}:{port}",
            api_key_env="ARK_API_KEY",
            poll_interval_seconds=0.02,
            environ={"ARK_API_KEY": "plat-key-secret-abcdef"},
        )
        started = time.monotonic()
        with pytest.raises(ArkMaClientError) as exc_info:
            client.send_turn_events(session_id="sesn-slow", text="hi", timeout_seconds=0.45)
        elapsed = time.monotonic() - started
        assert exc_info.value.failure_kind == "executor_timeout"
        assert post_count[0] == 1
        assert elapsed < 0.9, f"slow body read outlived deadline: {elapsed:.3f}s"
    finally:
        server.shutdown()
        server.server_close()


def test_ark_ma_http_client_aborts_slow_503_error_body_at_wall_deadline() -> None:
    import time
    from urllib.parse import parse_qs, urlparse

    post_count = [0]
    mode = ["slow_503"]
    error_body = json.dumps({"error": "upstream temporarily unavailable", "detail": "x" * 120}).encode("utf-8")

    class Error503Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            qs = parse_qs(urlparse(self.path).query)
            limit = int(qs.get("limit", ["50"])[0])
            if limit <= 5:
                body = json.dumps({"data": [], "next_page": None}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(503)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(error_body)))
            self.end_headers()
            if mode[0] == "fast_503":
                self.wfile.write(error_body)
                return
            step = max(1, len(error_body) // 7)
            for idx in range(0, len(error_body), step):
                try:
                    self.wfile.write(error_body[idx : idx + step])
                    self.wfile.flush()
                except OSError:
                    return
                time.sleep(0.2)

        def do_POST(self) -> None:  # noqa: N802
            post_count[0] += 1
            length = int(self.headers.get("Content-Length") or "0")
            if length:
                self.rfile.read(length)
            body = json.dumps({"data": [{"id": "sevt-u-503", "type": "user.message"}]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Error503Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    try:
        client = ArkMaHttpClient(
            base_url=f"http://{host}:{port}",
            api_key_env="ARK_API_KEY",
            poll_interval_seconds=0.02,
            environ={"ARK_API_KEY": "plat-key-secret-abcdef"},
        )
        started = time.monotonic()
        with pytest.raises(ArkMaClientError) as slow_exc:
            client.send_turn_events(session_id="sesn-503", text="hi", timeout_seconds=0.45)
        elapsed = time.monotonic() - started
        assert slow_exc.value.failure_kind == "executor_timeout"
        assert post_count[0] == 1
        assert elapsed < 0.9, f"slow 503 body outlived deadline: {elapsed:.3f}s"

        post_count[0] = 0
        mode[0] = "fast_503"
        with pytest.raises(ArkMaClientError) as fast_exc:
            client.send_turn_events(session_id="sesn-503", text="hi", timeout_seconds=3.0)
        assert fast_exc.value.failure_kind == "contract_rejected"
        assert "503" in str(fast_exc.value)
        assert post_count[0] == 1
    finally:
        server.shutdown()
        server.server_close()


def test_ark_ma_http_client_retries_get_on_truncated_503_error_body() -> None:
    from urllib.parse import parse_qs, urlparse

    post_count = [0]
    poll_attempts = [0]
    fail_forever = [False]

    class Truncated503Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            qs = parse_qs(urlparse(self.path).query)
            limit = int(qs.get("limit", ["50"])[0])
            if limit <= 5:
                body = json.dumps({"data": [], "next_page": None}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            poll_attempts[0] += 1
            if fail_forever[0] or poll_attempts[0] == 1:
                # Advertise 200 bytes in Content-Length, send only 18 bytes, and close socket -> IncompleteRead.
                self.send_response(503)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", "200")
                self.end_headers()
                self.wfile.write(b'{"error":"cut_off"')
                self.wfile.flush()
                self.close_connection = True
                return
            body = json.dumps(
                {
                    "data": [
                        {"id": "sevt-idle-1", "type": "session.status_idle", "stop_reason": {"type": "end_turn"}},
                        {"id": "sevt-msg-1", "type": "agent.message", "content": [{"type": "text", "text": "RECOVERED"}]},
                        {"id": "sevt-u-1", "type": "user.message", "content": [{"type": "text", "text": "hi"}]},
                    ],
                    "next_page": None,
                }
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:  # noqa: N802
            post_count[0] += 1
            length = int(self.headers.get("Content-Length") or "0")
            if length:
                self.rfile.read(length)
            body = json.dumps({"data": [{"id": "sevt-u-1", "type": "user.message"}]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Truncated503Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    try:
        client = ArkMaHttpClient(
            base_url=f"http://{host}:{port}",
            api_key_env="ARK_API_KEY",
            poll_interval_seconds=0.02,
            environ={"ARK_API_KEY": "plat-key-secret-abcdef"},
        )
        events = client.send_turn_events(session_id="sesn-trunc-503", text="hi", timeout_seconds=5.0)
        assert any(ev.get("type") == "agent.message" for ev in events)
        assert post_count[0] == 1
        assert poll_attempts[0] == 2

        post_count[0] = 0
        poll_attempts[0] = 0
        fail_forever[0] = True
        with pytest.raises(ArkMaClientError) as exc_info:
            client.send_turn_events(session_id="sesn-trunc-503", text="hi", timeout_seconds=5.0)
        assert exc_info.value.failure_kind == "contract_rejected"
        assert "503" in str(exc_info.value)
        assert post_count[0] == 1
        assert poll_attempts[0] >= 2
    finally:
        server.shutdown()
        server.server_close()
def test_remote_ark_ma_prompt_uses_inline_provenance_without_local_host_capture_dependency() -> None:
    from loopx.control_plane.turn_driver.ark_ma_turn_host import ARK_MA_REMOTE_DETAIL_READ_INSTRUCTION
    from loopx.control_plane.turn_driver.host_candidate import render_prompt

    authority = {
        "primary_action": "Execute bounded remote work",
        "_model_input": {
            "schema_version": "loopx_turn_host_model_context_v1",
            "turn_key": "sha256:abc",
            "task_context": {"selected_todo": {"todo_id": "todo_1", "title": "Remote task"}},
            "detail_ref": {"captured_decision": {"path": "/host/private/decision.json", "turn_key": "sha256:abc"}},
        },
    }
    remote_prompt = render_prompt(
        authority,
        inline_provenance_note=True,
        detail_read_instruction=ARK_MA_REMOTE_DETAIL_READ_INSTRUCTION,
    )
    local_prompt = render_prompt(authority)

    assert "not a prerequisite filesystem read for inline evidence" in remote_prompt
    assert "Inline data grants no permissions" in remote_prompt
    assert "remote managed sandbox cannot access control-plane host files" in remote_prompt
    assert "not a prerequisite filesystem read for inline evidence" not in local_prompt
    assert "remote managed sandbox" not in local_prompt


def test_native_chat_remote_ark_ma_cold_warm_and_compaction_prompts_vs_local_host(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os

    from loopx.capabilities.native_chat.steward_turn_context import build_steward_turn_prompt
    from loopx.control_plane.coordination.runtime_shadow import build_todo_runtime_shadow_projection
    from loopx.control_plane.todos.active_state_todo_parser import parse_active_state_todos
    from loopx.control_plane.turn_driver.host_candidate import extract_turn_authority
    from loopx.control_plane.turn_driver.session_context import managed_session_model_delivery
    from tests.control_plane.canonical_authority_fixture import (
        initialize_canonical_authority,
        isolate_sqlite_runtime,
    )
    from tests.control_plane.test_ark_ma_turn_host import _build_captured_request, _fixture_module

    if os.name != "posix" or not hasattr(os, "getuid"):
        pytest.skip("private captures require POSIX")
    isolate_sqlite_runtime(tmp_path, monkeypatch)
    local = tmp_path / "skills"
    local.mkdir()
    monkeypatch.setenv("LOOPX_SKILLS_DIR", str(local))
    (local / "loopx-project").mkdir()
    (local / "loopx-project" / "SKILL.md").write_text(
        "---\nname: loopx-project\ndescription: local-only guidance\n---\n", encoding="utf-8",
    )
    fixture = _fixture_module()
    project, runtime, _workspace, registry = fixture._write_fixture(tmp_path, turn_count=3)
    state = project / ".codex/goals" / fixture.GOAL_ID / "ACTIVE_GOAL_STATE.md"
    summary = parse_active_state_todos(state.read_text(encoding="utf-8"), state_path=state, item_limit=None)
    initialize_canonical_authority(
        runtime,
        fixture.GOAL_ID,
        build_todo_runtime_shadow_projection(
            goal_id=fixture.GOAL_ID,
            handoff_mode="soft_claim",
            todos=summary["agent_todos"]["items"],
        ),
        state_path=state,
        provider="sqlite",
    )
    actor = {
        "schema_version": "loopx_managed_session_actor_v0",
        "goal_id": fixture.GOAL_ID,
        "agent_id": "codex-main-control",
        "session_id": "sess-ma-chat",
        "workspace_path": str(project),
    }
    remote_policy = {
        "type": "remote_managed_sandbox",
        "sandboxEnforced": True,
        "readOnlyEnforced": False,
        "workspacePath": str(project),
        "admittedWriteScope": "workspace_write",
    }

    def render_native(req_tid: str, *, host: str, epoch: str, session_key: str) -> str:
        captured = _build_captured_request(tmp_path, fixture, project, runtime, registry, tid=req_tid, action="resume")
        is_remote = host == ARK_MA_CHAT_AGENT_ID
        authority = extract_turn_authority(captured, allow_local_capture_reader=not is_remote)
        deliver = managed_session_model_delivery(
            root=runtime / "context-delivery",
            host=host,
            native_session=session_key,
            session_id="sess-ma-chat",
            identity=authority["_work_identity"],
            policy=remote_policy,
            capture_id=str(captured["turn_key"]),
            epoch=epoch,
            remote_sandbox=is_remote,
        )
        return build_steward_turn_prompt(
            object(),
            actor=actor,
            session_id="sess-ma-chat",
            request={"host": host, "work_kind": "native_turn"},
            authority=authority,
            context={},
            report_work=False,
            governance_work=False,
            managed_turn_active=True,
            steward_advancement=False,
            report_context="",
            deliver_model_input=deliver,
        )

    # Remote Ark MA: Turn 1 cold (inline sources) -> Turn 2 warm delta (remote recovery, no local commands) -> Turn 3 post-compaction cold
    ma_t1 = render_native("chat-ma-1", host=ARK_MA_CHAT_AGENT_ID, epoch="ep-1", session_key="sesn-chat-1")
    assert "Turn request:" in ma_t1
    assert '"sources":[' in ma_t1
    assert '"sources_offloaded":true' not in ma_t1
    assert '"captured_decision":{' in ma_t1 and '"sha256":' in ma_t1
    assert "`loopx-project`" in ma_t1
    assert "Loaded LoopX workflow skills" not in ma_t1
    assert "local-only guidance" not in ma_t1
    assert "remote managed sandbox cannot access control-plane host files" in ma_t1

    ma_t2 = render_native("chat-ma-2", host=ARK_MA_CHAT_AGENT_ID, epoch="ep-1", session_key="sesn-chat-1")
    assert '"continuity_basis":"captured_file"' in ma_t2
    assert len(ma_t2.encode()) < len(ma_t1.encode())
    assert "remote managed sandbox cannot access control-plane host files" in ma_t2
    assert "remote_context_recovery_required" in ma_t2
    assert "recovery.command" not in ma_t2
    assert "detail_ref.context_read" not in ma_t2
    assert '"recovery":{' not in ma_t2

    from loopx.control_plane.turn_driver.session_context import requires_remote_context_recovery

    assert requires_remote_context_recovery({"result_kind": "wait", "classification": "waiting_external_ci"}) is False
    assert (
        requires_remote_context_recovery(
            {"result_kind": "wait", "classification": "remote_context_recovery_required"}
        )
        is True
    )

    ma_t3 = render_native("chat-ma-3", host=ARK_MA_CHAT_AGENT_ID, epoch="ep-2", session_key="sesn-chat-1")
    assert "Turn request:" in ma_t3
    assert '"sources":[' in ma_t3
    assert '"sources_offloaded":true' not in ma_t3

    # Local host parity: codex-app-server retains thin offloaded view + local recovery.command on warm delta
    local_t1 = render_native("chat-local-1", host="codex-app-server", epoch="ep-1", session_key="thr-local-1")
    assert '"sources_offloaded":true' in local_t1
    assert "remote managed sandbox cannot access control-plane host files" not in local_t1

    local_t2 = render_native("chat-local-2", host="codex-app-server", epoch="ep-1", session_key="thr-local-1")
    assert '"continuity_basis":"captured_file"' in local_t2
    assert "recovery.command" in local_t2
    assert '"recovery":{"command":' in local_t2


def test_ark_ma_chat_adapter_releases_launch_guard_before_polling_and_tools(tmp_path: Path) -> None:
    from contextlib import contextmanager

    guard_state = {"active": False, "entered": 0, "exited": 0}
    observed_requests: list[tuple[str, str, bool]] = []
    observed_tool_guard_active: list[bool] = []
    observed_stream_guard_active: list[bool] = []

    @contextmanager
    def tracking_guard():
        guard_state["active"] = True
        guard_state["entered"] += 1
        try:
            yield
        finally:
            guard_state["active"] = False
            guard_state["exited"] += 1

    class _StubHttpClient(ArkMaHttpClient):
        def __init__(self) -> None:
            super().__init__(
                base_url="http://127.0.0.1:1/v1",
                poll_interval_seconds=0.01,
                environ={"ARK_API_KEY": "test-key"},
            )
            object.__setattr__(self, "_poll_step", 0)

        def _request_json(
            self,
            method: str,
            path: str,
            *,
            body: Any = None,
            extra_headers: Any = None,
            timeout_seconds: float | None = None,
            deadline: float | None = None,
        ) -> dict[str, Any]:
            observed_requests.append((method, path, guard_state["active"]))
            if method == "GET" and "/events" in path:
                step = int(object.__getattribute__(self, "_poll_step"))
                object.__setattr__(self, "_poll_step", step + 1)
                if step == 0:
                    return {"data": []}
                if step == 1:
                    return {
                        "data": [
                            {"id": "ev-user-1", "type": "user.message"},
                            {"id": "ev-tool-1", "type": "agent.tool_use", "name": "bash", "input": {"command": "echo hi"}},
                            {
                                "id": "ev-req-1",
                                "type": "session.status_idle",
                                "stop_reason": {"type": "requires_action", "event_ids": ["ev-tool-1"]},
                            },
                        ]
                    }
                return {
                    "data": [
                        {"id": "ev-tr-1", "type": "user.tool_result"},
                        {
                            "id": "ev-msg-1",
                            "type": "agent.message",
                            "content": [{"type": "text", "text": "done cleanly"}],
                        },
                        {"id": "ev-idle-2", "type": "session.status_idle", "stop_reason": {"type": "end_turn"}},
                    ]
                }
            if method == "POST" and "/events" in path:
                ev_type = body["events"][0]["type"]
                if ev_type == "user.message":
                    return {"data": [{"id": "ev-user-1", "type": "user.message"}]}
                return {"data": [{"id": "ev-tr-1", "type": "user.tool_result"}]}
            raise AssertionError(f"Unexpected request: {method} {path}")

    client = _StubHttpClient()
    adapter = ArkMaChatAdapter(
        work_dir=tmp_path,
        ark_agent_id="agent-test",
        session_id="sesn-existing",
        client=client,
        self_hosted_tools=True,
    )
    adapter._launch_guard = tracking_guard

    from loopx.chat import ark_ma_chat_adapter as adapter_mod

    original_builder = adapter_mod.build_workspace_self_hosted_tool_executor

    def fake_tool_builder(*, work_dir: Path, read_only: bool = False):
        def _exec(tool_use: Any, timeout: float | None) -> tuple[str, bool]:
            observed_tool_guard_active.append(guard_state["active"])
            return "ok", False

        return _exec

    adapter_mod.build_workspace_self_hosted_tool_executor = fake_tool_builder
    try:
        result = adapter.start_turn(
            "hello",
            event_sink=lambda kind, payload: observed_stream_guard_active.append(guard_state["active"]),
        )
    finally:
        adapter_mod.build_workspace_self_hosted_tool_executor = original_builder

    assert result["message"] == "done cleanly"
    assert guard_state == {"active": False, "entered": 1, "exited": 1}
    user_posts = [item for item in observed_requests if item[0] == "POST" and item[1].endswith("/events")]
    assert user_posts[0][2] is True
    assert user_posts[1][2] is False
    poll_gets = [item for item in observed_requests if item[0] == "GET" and "/events" in item[1]]
    assert poll_gets and all(active is False for _, _, active in poll_gets)
    assert observed_tool_guard_active == [False]
    assert observed_stream_guard_active and all(active is False for active in observed_stream_guard_active)


def test_ark_ma_chat_adapter_rejected_launch_guard_blocks_dispatch(tmp_path: Path) -> None:
    from contextlib import contextmanager

    posted: list[Any] = []

    @contextmanager
    def rejecting_guard():
        raise RuntimeError("goal_stopped_before_dispatch")
        yield

    class _NoPostClient(ArkMaHttpClient):
        def _request_json(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
            if method == "GET":
                return {"data": []}
            posted.append((method, path))
            return {"data": []}

    adapter = ArkMaChatAdapter(
        work_dir=tmp_path,
        ark_agent_id="agent-test",
        session_id="sesn-existing",
        client=_NoPostClient(base_url="http://127.0.0.1:1/v1", environ={"ARK_API_KEY": "test-key"}),
    )
    adapter._launch_guard = rejecting_guard
    with pytest.raises(RuntimeError, match="goal_stopped_before_dispatch"):
        adapter.start_turn("hello")
    assert posted == []


def test_ark_ma_http_client_create_session_releases_launch_guard_before_readiness_poll() -> None:
    from contextlib import contextmanager

    guard_state = {"active": False, "entered": 0, "exited": 0}
    observed: list[tuple[str, str, bool]] = []

    @contextmanager
    def tracking_guard():
        guard_state["active"] = True
        guard_state["entered"] += 1
        try:
            yield
        finally:
            guard_state["active"] = False
            guard_state["exited"] += 1

    class _CreateStubClient(ArkMaHttpClient):
        def _request_json(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
            observed.append((method, path, guard_state["active"]))
            if method == "POST" and path == "/sessions":
                return {"id": "sesn-new", "status": "creating"}
            if method == "GET" and path == "/sessions/sesn-new":
                return {"id": "sesn-new", "status": "idle"}
            raise AssertionError(f"Unexpected request: {method} {path}")

    client = _CreateStubClient(
        base_url="http://127.0.0.1:1/v1",
        poll_interval_seconds=0.01,
        environ={"ARK_API_KEY": "test-key"},
    )
    created = client.create_session(agent_id="agent-test", title="test", launch_guard=tracking_guard)
    assert created["id"] == "sesn-new"
    assert guard_state == {"active": False, "entered": 1, "exited": 1}
    assert observed == [
        ("POST", "/sessions", True),
        ("GET", "/sessions/sesn-new", False),
    ]


def test_ark_ma_subprocess_client_releases_launch_guard_before_waiting_for_output(tmp_path: Path) -> None:
    from contextlib import contextmanager
    import sys
    fcntl = pytest.importorskip("fcntl")
    from loopx.control_plane.turn_driver.ark_ma_turn_host import ArkMaSubprocessClient

    lock_file = tmp_path / "dispatch.lock"
    lock_file.write_text("", encoding="utf-8")
    fake_cli = tmp_path / "fake-cli.py"
    fake_cli.write_text(
        "import fcntl, json, sys, time\n"
        f"lock_path = {str(lock_file)!r}\n"
        "acquired = False\n"
        "for _ in range(50):\n"
        "    with open(lock_path, 'r+') as fh:\n"
        "        try:\n"
        "            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
        "            acquired = True\n"
        "            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)\n"
        "            break\n"
        "        except BlockingIOError:\n"
        "            time.sleep(0.02)\n"
        "print(json.dumps({'type': 'agent.message', 'content': [{'type': 'text', 'text': 'unlocked' if acquired else 'still_locked'}]}))\n"
        "print(json.dumps({'type': 'session.status_idle', 'stop_reason': {'type': 'end_turn'}}))\n",
        encoding="utf-8",
    )
    wrapper = tmp_path / "fake-cli"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {fake_cli} \"$@\"\n", encoding="utf-8")
    wrapper.chmod(0o755)

    @contextmanager
    def file_lock_guard():
        with open(lock_file, "r+", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

    client = ArkMaSubprocessClient(cli_executable=str(wrapper))
    events = client.send_turn_events(
        session_id="sesn-sub",
        text="hello",
        timeout_seconds=10.0,
        launch_guard=file_lock_guard,
    )
    assert events[0]["content"][0]["text"] == "unlocked"


def test_ark_ma_subprocess_create_session_releases_launch_guard_before_exit(tmp_path: Path) -> None:
    from contextlib import contextmanager
    import sys
    fcntl = pytest.importorskip("fcntl")
    from loopx.control_plane.turn_driver.ark_ma_turn_host import ArkMaSubprocessClient

    lock_file = tmp_path / "create-dispatch.lock"
    lock_file.write_text("", encoding="utf-8")
    fake_cli = tmp_path / "fake-create-cli.py"
    fake_cli.write_text(
        "import fcntl, json, sys, time\n"
        f"lock_path = {str(lock_file)!r}\n"
        "acquired = False\n"
        "for _ in range(50):\n"
        "    with open(lock_path, 'r+') as fh:\n"
        "        try:\n"
        "            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
        "            acquired = True\n"
        "            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)\n"
        "            break\n"
        "        except BlockingIOError:\n"
        "            time.sleep(0.02)\n"
        "if 'create' in sys.argv:\n"
        "    print(json.dumps({'id': 'sesn-unlocked' if acquired else 'sesn-locked'}))\n"
        "else:\n"
        "    print(json.dumps({'type': 'agent.message', 'content': [{'type': 'text', 'text': 'ok' if acquired else 'locked'}]}))\n"
        "    print(json.dumps({'type': 'session.status_idle', 'stop_reason': {'type': 'end_turn'}}))\n",
        encoding="utf-8",
    )
    wrapper = tmp_path / "fake-create-cli"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {fake_cli} \"$@\"\n", encoding="utf-8")
    wrapper.chmod(0o755)

    @contextmanager
    def file_lock_guard():
        with open(lock_file, "r+", encoding="utf-8") as fh:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)

    client = ArkMaSubprocessClient(cli_executable=str(wrapper))
    created = client.create_session(
        agent_id="agent-test",
        title="fresh-session",
        timeout_seconds=10.0,
        launch_guard=file_lock_guard,
    )
    assert created["id"] == "sesn-unlocked"

    adapter = ArkMaChatAdapter(
        work_dir=tmp_path,
        ark_agent_id="agent-test",
        client=client,
    )
    adapter._launch_guard = file_lock_guard
    assert adapter._ensure_session() == "sesn-unlocked"


def test_ark_ma_subprocess_timeout_does_not_wait_for_helper_holding_pipes(tmp_path: Path) -> None:
    import sys
    import time
    from loopx.control_plane.turn_driver.ark_ma_turn_host import ArkMaSubprocessClient

    fake_cli = tmp_path / "fake-hang-cli.py"
    fake_cli.write_text(
        "import subprocess, sys, time\n"
        "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(4.0)'], close_fds=False)\n"
        "time.sleep(10.0)\n",
        encoding="utf-8",
    )
    wrapper = tmp_path / "fake-hang-cli"
    wrapper.write_text(f"#!/bin/sh\nexec {sys.executable} {fake_cli} \"$@\"\n", encoding="utf-8")
    wrapper.chmod(0o755)

    client = ArkMaSubprocessClient(cli_executable=str(wrapper))
    started = time.monotonic()
    with pytest.raises(ArkMaClientError) as exc_info:
        client.send_turn_events(session_id="sesn-hang", text="hi", timeout_seconds=0.5)
    elapsed = time.monotonic() - started
    assert exc_info.value.failure_kind == "executor_timeout"
    assert elapsed < 1.8, f"timeout cleanup hung waiting on inherited pipes: {elapsed:.2f}s"
