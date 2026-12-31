from __future__ import annotations

import http.client
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from loopx.chat.server import ChatHTTPServer, ChatRequestHandler
from loopx.chat.store import ChatSessionStore
from loopx.extensions.lark.cli_resolution import LarkCliResolution

REPO_ROOT = Path(__file__).resolve().parents[1]
GATEWAY_ENTRY = REPO_ROOT / "loopx" / "control_plane" / "chat" / "http_gateway_server.ts"


class _StubRuntimeController:
    def capabilities(self) -> list[dict[str, object]]:
        return []

    def recover_exited_turn(self, _session_id: str, _turn_id: str | None = None) -> None:
        return None

    def owns_turn_worker(self, _session_id: str, _turn_id: str) -> bool:
        return False

    def close(self) -> None:
        return None


def _start_python_chat_server(runtime_root: Path) -> tuple[ChatHTTPServer, threading.Thread]:
    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.verbose = False
    server.selected_goal_id = None
    server.registry_path = runtime_root / "missing-registry.json"
    server.runtime_root_override = str(runtime_root)
    server.runtime_root = runtime_root
    server.chat_store = ChatSessionStore(runtime_root)
    server.scan_roots = []
    server.limit = 20
    server.runtime_controller = _StubRuntimeController()
    server.goal_subagent_configuration_enabled = False
    server.lark_cli_resolution = LarkCliResolution(
        command=None,
        available=False,
        source="missing",
        version=None,
        error_code="lark_cli_not_installed",
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def _start_ts_gateway(
    upstream_port: int,
    extra_env: dict[str, str],
    extra_args: list[str] | None = None,
) -> tuple[subprocess.Popen[str], dict[str, Any]]:
    node = shutil.which("node")
    assert node is not None, "node 24 runtime is required for TS Chat HTTP Gateway parity test"
    env = {**os.environ, **extra_env}
    cmd = [
        node,
        "--no-warnings",
        "--experimental-strip-types",
        str(GATEWAY_ENTRY),
        "--host",
        "127.0.0.1",
        "--port",
        "0",
        "--upstream",
        f"http://127.0.0.1:{upstream_port}",
        "--python-version",
        f"{sys.version_info.major}.{sys.version_info.minor}",
        "--install-channel",
        "source",
    ]
    if extra_args:
        cmd.extend(extra_args)
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=env,
    )
    assert proc.stdout is not None
    line = proc.stdout.readline()
    if not line:
        stderr = proc.stderr.read() if proc.stderr else ""
        raise AssertionError(f"TS gateway exited early: {stderr}")
    ready = json.loads(line)
    assert ready["schema_version"] == "loopx_chat_http_gateway_ready_v0"
    assert ready["upstream"] == f"http://127.0.0.1:{upstream_port}"
    return proc, ready


def _http_request(
    port: int,
    method: str,
    path: str,
    *,
    body: dict[str, Any] | str | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        req_headers = dict(headers or {})
        raw_body: bytes | None = None
        if isinstance(body, dict):
            raw_body = json.dumps(body).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json")
        elif isinstance(body, str):
            raw_body = body.encode("utf-8")
        conn.request(method, path, body=raw_body, headers=req_headers)
        resp = conn.getresponse()
        data = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, resp_headers, data
    finally:
        conn.close()


def test_ts_chat_http_gateway_parity_with_python_server(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    default_runtime_root = home / ".loopx"
    default_runtime_root.mkdir(parents=True)
    # Intentionally distinct from home / ".loopx" to prove usage-ping.json stays machine-local.
    goal_runtime_root = tmp_path / "goal-runtime"
    goal_runtime_root.mkdir(parents=True)
    # loopx.paths binds DEFAULT_RUNTIME_ROOT / LEGACY_RUNTIME_ROOT at import time.
    monkeypatch.setattr("loopx.paths.DEFAULT_RUNTIME_ROOT", default_runtime_root)
    monkeypatch.setattr("loopx.paths.LEGACY_RUNTIME_ROOT", home / ".codex" / "loopx")
    usage_env = {
        "HOME": str(home),
        "USERPROFILE": str(home),
        "LOOPX_USAGE_PING": "1",
        "LOOPX_USAGE_PING_ENDPOINT": "http://127.0.0.1:8787/v1/ping",
        "DO_NOT_TRACK": "0",
        "CI": "0",
    }
    for key, val in usage_env.items():
        monkeypatch.setenv(key, val)
    monkeypatch.setattr(
        "loopx.chat.status_api.collect_status",
        lambda **_kwargs: {"ok": True, "source_stub": "parity"},
    )

    py_server, py_thread = _start_python_chat_server(goal_runtime_root)
    gw_proc: subprocess.Popen[str] | None = None
    try:
        gw_proc, ready = _start_ts_gateway(py_server.server_port, usage_env)
        py_port = py_server.server_port
        gw_port = int(ready["port"])

        # 1. Gateway health endpoint
        status, _, data = _http_request(gw_port, "GET", "/api/chat/gateway/health")
        assert status == 200
        health = json.loads(data)
        assert health["ok"] is True
        assert health["upstream"] == {
            "url": f"http://127.0.0.1:{py_port}",
            "reachable": True,
            "status": 200,
        }
        assert "/api/chat/usage-statistics" in health["native_routes"]

        # 2. CORS preflight parity (allowed same-origin & denied foreign origin)
        py_origin = f"http://127.0.0.1:{py_port}"
        gw_origin = f"http://127.0.0.1:{gw_port}"
        py_opt_status, py_opt_hdrs, _ = _http_request(
            py_port, "OPTIONS", "/api/chat/capabilities", headers={"Origin": py_origin}
        )
        gw_opt_status, gw_opt_hdrs, _ = _http_request(
            gw_port, "OPTIONS", "/api/chat/capabilities", headers={"Origin": gw_origin}
        )
        assert gw_opt_status == py_opt_status == 204
        assert gw_opt_hdrs["access-control-allow-origin"] == gw_origin
        assert gw_opt_hdrs["access-control-allow-methods"] == py_opt_hdrs["access-control-allow-methods"]
        assert gw_opt_hdrs["access-control-allow-headers"] == py_opt_hdrs["access-control-allow-headers"]
        assert gw_opt_hdrs["vary"] == py_opt_hdrs["vary"]

        py_deny_status, py_deny_hdrs, _ = _http_request(
            py_port, "GET", "/api/chat/capabilities", headers={"Origin": "https://evil.example"}
        )
        gw_deny_status, gw_deny_hdrs, _ = _http_request(
            gw_port, "GET", "/api/chat/capabilities", headers={"Origin": "https://evil.example"}
        )
        assert gw_deny_status == py_deny_status == 403
        assert "access-control-allow-origin" not in gw_deny_hdrs
        assert "access-control-allow-origin" not in py_deny_hdrs

        # 3. Proxied /api/chat/capabilities parity (including browser Origin matching gateway Host!)
        py_cap_status, _, py_cap_raw = _http_request(
            py_port, "GET", "/api/chat/capabilities", headers={"Origin": py_origin}
        )
        gw_cap_status, gw_cap_hdrs, gw_cap_raw = _http_request(
            gw_port, "GET", "/api/chat/capabilities", headers={"Origin": gw_origin}
        )
        assert gw_cap_status == py_cap_status == 200
        assert gw_cap_hdrs["access-control-allow-origin"] == gw_origin
        assert json.loads(gw_cap_raw) == json.loads(py_cap_raw)

        # 4. Proxied /api/chat/status parity
        py_st_status, _, py_st_raw = _http_request(py_port, "GET", "/api/chat/status")
        gw_st_status, _, gw_st_raw = _http_request(gw_port, "GET", "/api/chat/status")
        assert gw_st_status == py_st_status
        assert json.loads(gw_st_raw) == json.loads(py_st_raw)

        # 5. Native TS /api/chat/usage-statistics vs Python ChatRequestHandler 1:1 parity
        py_u_status, _, py_u_raw = _http_request(py_port, "GET", "/api/chat/usage-statistics")
        gw_u_status, _, gw_u_raw = _http_request(gw_port, "GET", "/api/chat/usage-statistics")
        assert gw_u_status == py_u_status == 200
        py_u_json = json.loads(py_u_raw)
        gw_u_json = json.loads(gw_u_raw)
        assert gw_u_json == py_u_json

        # Acknowledge via TS Gateway, read back via Python
        ack_status, _, ack_raw = _http_request(
            gw_port, "POST", "/api/chat/usage-statistics", body={"notice": gw_u_json["notice"]}
        )
        assert ack_status == 200
        ack_json = json.loads(ack_raw)
        assert ack_json["sending"] is True
        assert (default_runtime_root / "usage-ping.json").is_file()
        assert not (goal_runtime_root / "usage-ping.json").exists()
        py_after_ack_status, _, py_after_ack_raw = _http_request(py_port, "GET", "/api/chat/usage-statistics")
        assert py_after_ack_status == 200
        assert json.loads(py_after_ack_raw) == ack_json

        # Stale notice -> exact 503 error_code parity
        stale_body = {"notice": {**gw_u_json["notice"], "version": 0}}
        py_stale_status, _, py_stale_raw = _http_request(py_port, "POST", "/api/chat/usage-statistics", body=stale_body)
        gw_stale_status, _, gw_stale_raw = _http_request(gw_port, "POST", "/api/chat/usage-statistics", body=stale_body)
        assert gw_stale_status == py_stale_status == 503
        assert json.loads(gw_stale_raw)["error_code"] == json.loads(py_stale_raw)["error_code"] == "usage_settings_unavailable"

        # Invalid context & malformed enabled -> exact 400 error_code parity
        for bad_body in ({"context": "invalid-ctx"}, {"enabled": "true"}, {"unknown": 1}):
            py_b_status, _, py_b_raw = _http_request(py_port, "POST", "/api/chat/usage-statistics", body=bad_body)
            gw_b_status, _, gw_b_raw = _http_request(gw_port, "POST", "/api/chat/usage-statistics", body=bad_body)
            assert gw_b_status == py_b_status == 400
            assert json.loads(gw_b_raw)["error_code"] == json.loads(py_b_raw)["error_code"] == "invalid_usage_settings"

        # PUT method parity (proxied -> Python 501)
        py_put_status, _, _ = _http_request(py_port, "PUT", "/api/chat/usage-statistics")
        gw_put_status, _, _ = _http_request(gw_port, "PUT", "/api/chat/usage-statistics")
        assert gw_put_status == py_put_status == 501

        # Enable via TS Gateway, disable via Python, confirm shared state
        en_status, _, en_raw = _http_request(gw_port, "POST", "/api/chat/usage-statistics", body={"enabled": True})
        assert en_status == 200 and json.loads(en_raw)["consent"] == "enabled"
        dis_status, _, dis_raw = _http_request(py_port, "POST", "/api/chat/usage-statistics", body={"enabled": False})
        assert dis_status == 200 and json.loads(dis_raw)["consent"] == "disabled"
        gw_dis_status, _, gw_dis_raw = _http_request(gw_port, "GET", "/api/chat/usage-statistics")
        assert gw_dis_status == 200 and json.loads(gw_dis_raw)["consent"] == "disabled"

        # 6. Real proxied session listing & SSE turn events stream parity
        session = py_server.chat_store.create_session(
            goal_id="goal-parity",
            agent_id="codex",
            adapter_kind="codex_cli",
            upstream_thread_id="thread-parity",
        )
        session_id = str(session["session_id"])
        turn, _ = py_server.chat_store.create_turn(
            session_id,
            client_turn_id="client-parity-1",
            message="hello",
        )
        turn_id = str(turn["turn_id"])
        py_server.chat_store.append_event(session_id, turn_id, kind="turn.started", payload={"ok": True})
        py_server.chat_store.update_turn(session_id, turn_id, status="completed")
        py_server.chat_store.append_event(session_id, turn_id, kind="turn.completed", payload={"ok": True})

        py_sess_status, _, py_sess_raw = _http_request(py_port, "GET", "/api/chat/sessions")
        gw_sess_status, _, gw_sess_raw = _http_request(gw_port, "GET", "/api/chat/sessions")
        assert gw_sess_status == py_sess_status == 200
        assert json.loads(gw_sess_raw) == json.loads(py_sess_raw)

        sse_path = f"/api/chat/sessions/{session_id}/turns/{turn_id}/events"
        py_sse_status, py_sse_hdrs, py_sse_raw = _http_request(py_port, "GET", sse_path)
        gw_sse_status, gw_sse_hdrs, gw_sse_raw = _http_request(gw_port, "GET", sse_path)
        assert gw_sse_status == py_sse_status == 200
        assert gw_sse_hdrs["content-type"].startswith("text/event-stream")
        assert gw_sse_hdrs["x-accel-buffering"] == py_sse_hdrs["x-accel-buffering"] == "no"
        assert gw_sse_raw == py_sse_raw
    finally:
        if gw_proc is not None:
            gw_proc.terminate()
            try:
                gw_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                gw_proc.kill()
                gw_proc.wait(timeout=5)
        py_server.shutdown()
        py_thread.join(timeout=5)
        py_server.server_close()


def test_ts_chat_http_gateway_native_store_routes_parity_with_python(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home"
    (home / ".loopx").mkdir(parents=True)
    goal_runtime_root = tmp_path / "goal-runtime"
    goal_runtime_root.mkdir(parents=True)
    monkeypatch.setattr("loopx.paths.DEFAULT_RUNTIME_ROOT", home / ".loopx")
    monkeypatch.setattr("loopx.paths.LEGACY_RUNTIME_ROOT", home / ".codex" / "loopx")
    env = {"HOME": str(home), "USERPROFILE": str(home)}

    py_server, py_thread = _start_python_chat_server(goal_runtime_root)
    gw_proc: subprocess.Popen[str] | None = None
    try:
        gw_proc, ready = _start_ts_gateway(
            py_server.server_port,
            env,
            extra_args=["--runtime-root", str(goal_runtime_root)],
        )
        py_port = py_server.server_port
        gw_port = int(ready["port"])

        # Health advertises native store-backed routes.
        h_status, _, h_raw = _http_request(gw_port, "GET", "/api/chat/gateway/health")
        assert h_status == 200
        health = json.loads(h_raw)
        assert "/api/chat/sessions" in health["native_routes"]
        assert "/api/chat/sessions/:session_id/turns/:turn_id/events" in health["native_routes"]

        session = py_server.chat_store.create_session(
            goal_id="goal-native-parity",
            agent_id="opencode",
            adapter_kind="oar_runtime",
            upstream_thread_id="thread-native-parity",
        )
        session_id = str(session["session_id"])
        turn, _ = py_server.chat_store.create_turn(
            session_id,
            client_turn_id="client-native-parity-1",
            message="hello native",
        )
        turn_id = str(turn["turn_id"])
        py_server.chat_store.append_event(session_id, turn_id, kind="turn.started", payload={"ok": True})
        py_server.chat_store.append_event(session_id, turn_id, kind="answer.delta", payload={"text": "hi"})
        py_server.chat_store.update_turn(session_id, turn_id, status="completed")
        py_server.chat_store.append_event(session_id, turn_id, kind="turn.completed", payload={"ok": True})

        # 1. GET /api/chat/sessions byte-for-byte parity (directly from Node 24).
        py_sess_status, _, py_sess_raw = _http_request(py_port, "GET", "/api/chat/sessions")
        gw_sess_status, _, gw_sess_raw = _http_request(gw_port, "GET", "/api/chat/sessions")
        assert gw_sess_status == py_sess_status == 200
        assert gw_sess_raw == py_sess_raw

        # 2. Live SSE frames parity (directly from Node 24).
        sse_path = f"/api/chat/sessions/{session_id}/turns/{turn_id}/events"
        py_sse_status, py_sse_hdrs, py_sse_raw = _http_request(py_port, "GET", sse_path)
        gw_sse_status, gw_sse_hdrs, gw_sse_raw = _http_request(gw_port, "GET", sse_path)
        assert gw_sse_status == py_sse_status == 200
        assert gw_sse_hdrs["content-type"].startswith("text/event-stream")
        assert gw_sse_hdrs["x-accel-buffering"] == py_sse_hdrs["x-accel-buffering"] == "no"
        assert gw_sse_raw == py_sse_raw

        # 3. Last-Event-ID reconnect parity.
        py_rec_status, _, py_rec_raw = _http_request(
            py_port, "GET", sse_path, headers={"Last-Event-ID": "1"}
        )
        gw_rec_status, _, gw_rec_raw = _http_request(
            gw_port, "GET", sse_path, headers={"Last-Event-ID": "1"}
        )
        assert gw_rec_status == py_rec_status == 200
        assert gw_rec_raw == py_rec_raw
    finally:
        if gw_proc is not None:
            gw_proc.terminate()
            try:
                gw_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                gw_proc.kill()
                gw_proc.wait(timeout=5)
        py_server.shutdown()
        py_thread.join(timeout=5)
        py_server.server_close()
