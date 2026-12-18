from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
import time
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

from loopx.chat.ark_ma_chat_adapter import ArkMaChatAdapter
from loopx.control_plane.turn_driver.ark_ma_http_transport import (
    ArkMaClientError,
    ArkMaHttpClient,
)
from loopx.control_plane.turn_driver.ark_ma_self_hosted_tools import (
    build_workspace_self_hosted_tool_executor,
    self_hosted_tools_enabled,
)


def test_self_hosted_tools_flag_defaults_off_and_executes_six_builtins(tmp_path: Path) -> None:
    assert self_hosted_tools_enabled({}) is False
    assert self_hosted_tools_enabled({"LOOPX_ARK_MA_SELF_HOSTED_TOOLS": "1"}) is True

    executor = build_workspace_self_hosted_tool_executor(work_dir=tmp_path, read_only=False)

    # write + read + edit + glob + grep + bash
    out, err = executor({"name": "write", "input": {"file_path": "sub/demo.txt", "content": "alpha\nbeta\n"}})
    assert not err and "wrote" in out

    out, err = executor({"name": "read", "input": {"file_path": "sub/demo.txt", "offset": 2, "limit": 1}})
    assert not err and "2: beta" in out

    out, err = executor(
        {"name": "edit", "input": {"file_path": "sub/demo.txt", "old_string": "beta", "new_string": "gamma"}}
    )
    assert not err and "edited" in out
    assert (tmp_path / "sub/demo.txt").read_text(encoding="utf-8") == "alpha\ngamma\n"

    out, err = executor({"name": "glob", "input": {"pattern": "**/*.txt"}})
    assert not err and "demo.txt" in out

    out, err = executor({"name": "grep", "input": {"pattern": "gamma"}})
    assert not err and "gamma" in out

    out, err = executor({"name": "bash", "input": {"command": "echo LOCAL_HOST_BASH_OK"}})
    assert not err and "LOCAL_HOST_BASH_OK" in out

    # Fail-closed boundaries: workspace escape, unknown tool, read-only mode
    out, err = executor({"name": "write", "input": {"file_path": "../escape.txt", "content": "nope"}})
    assert err and "escapes workspace root" in out

    out, err = executor({"name": "unknown_tool", "input": {}})
    assert err and "unsupported" in out

    ro_executor = build_workspace_self_hosted_tool_executor(work_dir=tmp_path, read_only=True)
    out, err = ro_executor({"name": "bash", "input": {"command": "echo hi"}})
    assert err and "read-only" in out
    out, err = ro_executor({"name": "write", "input": {"file_path": "x.txt", "content": "x"}})
    assert err and "read-only" in out
    out, err = ro_executor({"name": "read", "input": {"file_path": "sub/demo.txt"}})
    assert not err and "gamma" in out


def test_self_hosted_read_only_bash_prefix_allowlist_and_grep_fallback_pruning(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ro_exec = build_workspace_self_hosted_tool_executor(
        work_dir=tmp_path,
        read_only=True,
        read_only_bash_prefixes=("python3 -c",),
    )

    out, err = ro_exec({"name": "bash", "input": {"command": 'python3 -c "print(12345)"'}})
    assert not err and "12345" in out

    out, err = ro_exec({"name": "bash", "input": {"command": "echo not_allowed"}})
    assert err and "read-only prefix allowlist" in out

    for chained in (
        'python3 -c "print(1)" && echo pwned',
        'python3 -c "print(1)"; echo pwned',
        'python3 -c "print(1)" | cat',
        'python3 -c "print(1)" > out.txt',
        'python3 -c "$(echo 1)"',
        'python3 -c "print(1)" &',
    ):
        out, err = ro_exec({"name": "bash", "input": {"command": chained}})
        assert err and "read-only mode" in out, f"expected fail-closed for {chained!r}, got {out!r}"

    out, err = ro_exec({"name": "write", "input": {"file_path": "blocked.txt", "content": "x"}})
    assert err and "read-only" in out

    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "packed.txt").write_text("NEEDLE_HIDDEN\n", encoding="utf-8")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "pkg.txt").write_text("NEEDLE_HIDDEN\n", encoding="utf-8")
    (tmp_path / "huge.txt").write_bytes(b"NEEDLE_HUGE\n" + (b"x" * (2 * 1024 * 1024 + 64)))
    (tmp_path / "visible.txt").write_text("NEEDLE_OK\n", encoding="utf-8")

    import loopx.control_plane.turn_driver.ark_ma_self_hosted_tools as tools_mod

    monkeypatch.setattr(tools_mod.shutil, "which", lambda _name: None)
    out, err = ro_exec({"name": "grep", "input": {"pattern": "NEEDLE"}})
    assert not err
    assert "NEEDLE_OK" in out
    assert "NEEDLE_HIDDEN" not in out
    assert "NEEDLE_HUGE" not in out


def test_ark_ma_http_client_self_hosted_requires_action_continuation_and_permission_gate(tmp_path: Path) -> None:
    posted_batches: list[dict[str, Any]] = []
    posted_headers: list[dict[str, str]] = []
    events: list[dict[str, Any]] = []
    permission_mode = ["allow"]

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
            parsed = urlparse(self.path)
            parts = [p for p in parsed.path.split("/") if p]
            if len(parts) == 4 and parts[:3] == ["api", "v3", "sessions"]:
                self._json(200, {"id": parts[3], "status": "idle"})
                return
            if len(parts) == 5 and parts[:3] == ["api", "v3", "sessions"] and parts[4] == "events":
                qs = parse_qs(parsed.query)
                data = list(reversed(events)) if qs.get("order", ["asc"])[0] == "desc" else list(events)
                limit = int(qs.get("limit", ["50"])[0])
                self._json(200, {"data": data[:limit], "next_page": None})
                return
            self._json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or "0")
            payload = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            parts = [p for p in urlparse(self.path).path.split("/") if p]
            if parts == ["api", "v3", "sessions"]:
                self._json(200, {"id": "sesn-sh-1", "status": "idle"})
                return
            if len(parts) == 5 and parts[:3] == ["api", "v3", "sessions"] and parts[4] == "events":
                posted_batches.append(payload)
                posted_headers.append({k.lower(): v for k, v in self.headers.items()})
                ev0 = payload["events"][0]
                if ev0["type"] == "user.message":
                    uid = f"sevt-u-{len(posted_batches)}"
                    cid = f"call-{len(posted_batches)}"
                    events.extend(
                        [
                            {"id": uid, "type": "user.message", "content": ev0["content"]},
                            {
                                "id": cid,
                                "type": "agent.tool_use",
                                "name": "bash",
                                "evaluated_permission": permission_mode[0],
                                "input": {"command": "echo RFC0049_HOST_DONE"},
                            },
                            {
                                "id": f"sevt-idle-ra-{len(posted_batches)}",
                                "type": "session.thread_status_idle",
                                "stop_reason": {"type": "requires_action", "event_ids": [cid]},
                            },
                            {
                                "id": f"sevt-idle-ra-sess-{len(posted_batches)}",
                                "type": "session.status_idle",
                                "stop_reason": {"type": "requires_action", "event_ids": [cid]},
                            },
                        ]
                    )
                    self._json(200, {"data": [{"id": uid, "type": "user.message"}]})
                    return
                if ev0["type"] == "user.tool_result":
                    tr_id = f"sevt-tr-{len(posted_batches)}"
                    tool_text = ev0["content"][0]["text"]
                    events.extend(
                        [
                            {"id": tr_id, "type": "user.tool_result", "tool_use_id": ev0["tool_use_id"]},
                            {
                                "id": f"sevt-msg-{len(posted_batches)}",
                                "type": "agent.message",
                                "content": [{"type": "text", "text": f"GOT:{tool_text.strip()}"}],
                            },
                            {
                                "id": f"sevt-end-{len(posted_batches)}",
                                "type": "span.model_request_end",
                                "provider": "byok",
                                "model_id": "test-model-v1",
                                "model_usage": {"input_tokens": 500, "output_tokens": 50, "cache_read_input_tokens": 200},
                            },
                            {
                                "id": f"sevt-idle-done-{len(posted_batches)}",
                                "type": "session.status_idle",
                                "stop_reason": {"type": "end_turn"},
                            },
                        ]
                    )
                    self._json(200, {"data": [{"id": tr_id, "type": "user.tool_result"}]})
                    return
            self._json(404, {"error": "not found"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    base_url = f"http://{host}:{port}"
    try:
        env = {
            "LOOPX_ARK_MA_AGENT_ID": "agent-sh-1",
            "LOOPX_ARK_MA_BASE_URL": base_url,
            "ARK_API_KEY": "plat-secret-123456",
            "LOOPX_ARK_MA_MODEL_AUTH_ENV": "BYOK_KEY",
            "BYOK_KEY": "byok-secret-654321",
            "LOOPX_ARK_MA_SELF_HOSTED_TOOLS": "1",
        }
        client = ArkMaHttpClient(
            base_url=base_url,
            api_key_env="ARK_API_KEY",
            model_auth_env="BYOK_KEY",
            poll_interval_seconds=0.02,
            environ=env,
        )
        adapter = ArkMaChatAdapter.start(work_dir=tmp_path, client=client, environ=env)
        assert adapter.capabilities()["self_hosted_tools"] is True

        resp = adapter.start_turn("run local bash", None)
        assert "RFC0049_HOST_DONE" in str(resp.get("message") or "")
        assert len(posted_batches) == 2
        assert posted_batches[0]["events"][0]["type"] == "user.message"
        assert posted_batches[1]["events"][0]["type"] == "user.tool_result"
        assert posted_batches[1]["events"][0]["tool_use_id"] == "call-1"
        assert len(posted_batches[1]["events"]) == 1
        assert posted_headers[1]["x-user-model-header-authorization"] == "Bearer byok-secret-654321"

        # Negative case: evaluated_permission == "ask" must fail closed without posting user.tool_result
        permission_mode[0] = "ask"
        posted_before = len(posted_batches)
        raw_events = client.send_turn_events(
            session_id="sesn-sh-1",
            text="needs confirmation",
            timeout_seconds=5.0,
            tool_executor=build_workspace_self_hosted_tool_executor(work_dir=tmp_path),
        )
        assert len(posted_batches) == posted_before + 1
        assert any(ev.get("type") == "agent.tool_use" and ev.get("evaluated_permission") == "ask" for ev in raw_events)
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize(
    "prior_stamp",
    [
        None,
        "2026-12-10T07:59:59Z",
        "2026-12-10T08:00:00Z",
        "2026-12-10T08:00:00.000Z",
    ],
)
def test_ark_ma_http_client_clears_stale_requires_action_and_respects_timeout_env(
    tmp_path: Path, prior_stamp: str | None
) -> None:
    posted_types: list[str] = []
    events: list[dict[str, Any]] = [
        {
            "id": "prior",
            "type": "user.message",
            "content": [{"type": "text", "text": "prior"}],
            **({"created_at": prior_stamp} if prior_stamp is not None else {}),
        },
        {
            "id": "call-old-orphaned",
            "type": "agent.tool_use",
            "name": "read",
            "input": {"path": "file.txt"},
            **({"created_at": prior_stamp} if prior_stamp is not None else {}),
        },
        {
            "id": "sevt-stale-ra",
            "type": "session.status_idle",
            "stop_reason": {"type": "requires_action", "event_ids": ["call-old-orphaned"]},
            "created_at": "2026-12-10T08:00:00Z",
        }
    ]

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
            parsed = urlparse(self.path)
            parts = [p for p in parsed.path.split("/") if p]
            if len(parts) == 4 and parts[:3] == ["api", "v3", "sessions"]:
                self._json(200, {"id": parts[3], "status": "idle"})
                return
            if len(parts) == 5 and parts[:3] == ["api", "v3", "sessions"] and parts[4] == "events":
                qs = parse_qs(parsed.query)
                data = list(reversed(events)) if qs.get("order", ["asc"])[0] == "desc" else list(events)
                limit = int(qs.get("limit", ["50"])[0])
                self._json(200, {"data": data[:limit], "next_page": None})
                return
            self._json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or "0")
            payload = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            parts = [p for p in urlparse(self.path).path.split("/") if p]
            if parts == ["api", "v3", "sessions"]:
                self._json(200, {"id": "sesn-sh-stale", "status": "idle"})
                return
            ev0 = payload["events"][0]
            ev_type = ev0["type"]
            posted_types.append(ev_type)
            if ev_type == "user.interrupt":
                events.extend(
                    [
                        {"id": "sevt-int-1", "type": "user.interrupt", "created_at": "2026-12-10T08:01:00Z"},
                        {
                            "id": "sevt-int-idle",
                            "type": "session.status_idle",
                            "stop_reason": {"type": "end_turn"},
                            "created_at": "2026-12-10T08:01:01Z",
                        },
                    ]
                )
                self._json(200, {"data": [{"id": "sevt-int-1", "type": "user.interrupt"}]})
                return
            if ev_type == "user.message":
                events.extend(
                    [
                        {"id": "sevt-u-new", "type": "user.message", "content": ev0["content"], "created_at": "2026-12-10T08:02:00Z"},
                        {"id": "sevt-m-new", "type": "agent.message", "content": [{"type": "text", "text": "RECOVERED_OK"}], "created_at": "2026-12-10T08:02:01Z"},
                        {"id": "sevt-i-new", "type": "session.status_idle", "stop_reason": {"type": "end_turn"}, "created_at": "2026-12-10T08:02:02Z"},
                    ]
                )
                self._json(200, {"data": [{"id": "sevt-u-new", "type": "user.message"}]})
                return
            self._json(404, {"error": "not found"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    try:
        env = {
            "LOOPX_ARK_MA_AGENT_ID": "agent-sh-2",
            "LOOPX_ARK_MA_BASE_URL": f"http://{host}:{port}",
            "ARK_API_KEY": "plat-secret-123456",
            "LOOPX_ARK_MA_SELF_HOSTED_TOOLS": "1",
            "LOOPX_ARK_MA_TIMEOUT_SECONDS": "1200",
        }
        client = ArkMaHttpClient(
            base_url=f"http://{host}:{port}",
            api_key_env="ARK_API_KEY",
            poll_interval_seconds=0.02,
            environ=env,
        )
        adapter = ArkMaChatAdapter.start(
            work_dir=tmp_path,
            resume_thread_id="sesn-sh-stale",
            client=client,
            environ=env,
        )
        assert adapter.timeout_sec == 1200.0
        resp = adapter.start_turn("recover from stale requires_action", None)
        assert "RECOVERED_OK" in str(resp.get("message") or "")
        assert posted_types == ["user.interrupt", "user.message"]

        unbounded_default = ArkMaChatAdapter.start(
            work_dir=tmp_path,
            resume_thread_id="sesn-unbounded-default",
            client=client,
            environ={
                "LOOPX_ARK_MA_AGENT_ID": "agent-sh-2",
                "LOOPX_ARK_MA_SELF_HOSTED_TOOLS": "1",
            },
        )
        assert unbounded_default.timeout_sec is None

        unbounded_zero = ArkMaChatAdapter.start(
            work_dir=tmp_path,
            resume_thread_id="sesn-unbounded-zero",
            client=client,
            timeout_sec=600.0,
            environ={
                "LOOPX_ARK_MA_AGENT_ID": "agent-sh-2",
                "LOOPX_ARK_MA_TIMEOUT_SECONDS": "0",
            },
        )
        assert unbounded_zero.timeout_sec is None
        assert unbounded_default.idle_timeout_sec == 600.0

        unbounded_idle_zero = ArkMaChatAdapter.start(
            work_dir=tmp_path,
            resume_thread_id="sesn-unbounded-idle-zero",
            client=client,
            environ={
                "LOOPX_ARK_MA_AGENT_ID": "agent-sh-2",
                "LOOPX_ARK_MA_IDLE_TIMEOUT_SECONDS": "0",
            },
        )
        assert unbounded_idle_zero.idle_timeout_sec is None
    finally:
        server.shutdown()
        server.server_close()


def test_ark_ma_self_hosted_cancel_during_tool_execution_skips_tool_result_post(tmp_path: Path) -> None:
    posted_types: list[str] = []
    events: list[dict[str, Any]] = []
    post_counter = 0
    (tmp_path / "sample.txt").write_text("hello-world\n", encoding="utf-8")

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
            parsed = urlparse(self.path)
            parts = [p for p in parsed.path.split("/") if p]
            if len(parts) == 4 and parts[:3] == ["api", "v3", "sessions"]:
                self._json(200, {"id": parts[3], "status": "idle"})
                return
            if len(parts) == 5 and parts[:3] == ["api", "v3", "sessions"] and parts[4] == "events":
                qs = parse_qs(parsed.query)
                data = list(reversed(events)) if qs.get("order", ["asc"])[0] == "desc" else list(events)
                limit = int(qs.get("limit", ["50"])[0])
                self._json(200, {"data": data[:limit], "next_page": None})
                return
            self._json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            nonlocal post_counter
            length = int(self.headers.get("Content-Length") or "0")
            payload = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            ev0 = payload["events"][0]
            ev_type = ev0["type"]
            posted_types.append(ev_type)
            post_counter += 1
            seq = post_counter
            if ev_type == "user.message":
                uid = f"sevt-u-{seq}"
                cid = f"call-read-{seq}"
                events.extend(
                    [
                        {"id": uid, "type": "user.message", "content": ev0["content"]},
                        {
                            "id": cid,
                            "type": "agent.tool_use",
                            "name": "read",
                            "evaluated_permission": "allow",
                            "input": {"file_path": "sample.txt"},
                        },
                        {
                            "id": f"sevt-ra-{seq}",
                            "type": "session.status_idle",
                            "stop_reason": {"type": "requires_action", "event_ids": [cid]},
                        },
                    ]
                )
                self._json(200, {"data": [{"id": uid, "type": "user.message"}]})
                return
            if ev_type == "user.tool_result":
                tr_id = f"sevt-tr-{seq}"
                events.extend(
                    [
                        {"id": tr_id, "type": "user.tool_result", "tool_use_id": ev0["tool_use_id"]},
                        {"id": f"sevt-msg-{seq}", "type": "agent.message", "content": [{"type": "text", "text": "READ_OK"}]},
                        {"id": f"sevt-done-{seq}", "type": "session.status_idle", "stop_reason": {"type": "end_turn"}},
                    ]
                )
                self._json(200, {"data": [{"id": tr_id, "type": "user.tool_result"}]})
                return
            if ev_type == "user.interrupt":
                int_id = f"sevt-int-{seq}"
                events.extend(
                    [
                        {"id": int_id, "type": "user.interrupt"},
                        {"id": f"sevt-int-idle-{seq}", "type": "session.status_idle", "stop_reason": {"type": "end_turn"}},
                    ]
                )
                self._json(200, {"data": [{"id": int_id, "type": "user.interrupt"}]})
                return
            self._json(404, {"error": "not found"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    try:
        client = ArkMaHttpClient(
            base_url=f"http://{host}:{port}",
            api_key_env="ARK_API_KEY",
            poll_interval_seconds=0.02,
            environ={"ARK_API_KEY": "plat-secret-123456"},
        )
        base_executor = build_workspace_self_hosted_tool_executor(work_dir=tmp_path)

        # Control: normal authorized read submits user.message + user.tool_result once.
        normal_events = client.send_turn_events(
            session_id="sesn-cancel",
            text="read file normally",
            timeout_seconds=5.0,
            tool_executor=base_executor,
        )
        assert any(ev.get("type") == "agent.message" for ev in normal_events)
        assert posted_types == ["user.message", "user.tool_result"]

        # Cancelled mid-tool: cancel_event fires while read is running -> ZERO user.tool_result POST, only user.interrupt.
        posted_types.clear()
        cancel_event = threading.Event()

        def cancelling_executor(ev: Any, rem: float | None) -> tuple[str, bool]:
            out = base_executor(ev, rem)
            cancel_event.set()
            return out

        client.send_turn_events(
            session_id="sesn-cancel",
            text="read file then stop",
            timeout_seconds=5.0,
            cancel_event=cancel_event,
            tool_executor=cancelling_executor,
        )
        assert posted_types == ["user.message", "user.interrupt"]
    finally:
        server.shutdown()
        server.server_close()


def test_ark_ma_self_hosted_timeout_matches_deadline_without_post_deadline_interrupt(tmp_path: Path) -> None:
    import time
    import pytest
    from loopx.control_plane.turn_driver.ark_ma_http_transport import ArkMaClientError

    posted_types: list[str] = []
    post_counter = 0
    events: list[dict[str, Any]] = []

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
            parsed = urlparse(self.path)
            parts = [p for p in parsed.path.split("/") if p]
            if len(parts) == 4 and parts[:3] == ["api", "v3", "sessions"]:
                self._json(200, {"id": parts[3], "status": "running"})
                return
            if len(parts) == 5 and parts[:3] == ["api", "v3", "sessions"] and parts[4] == "events":
                qs = parse_qs(parsed.query)
                data = list(reversed(events)) if qs.get("order", ["asc"])[0] == "desc" else list(events)
                limit = int(qs.get("limit", ["50"])[0])
                self._json(200, {"data": data[:limit], "next_page": None})
                return
            self._json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            nonlocal post_counter
            length = int(self.headers.get("Content-Length") or "0")
            payload = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            ev0 = payload["events"][0]
            ev_type = ev0["type"]
            posted_types.append(ev_type)
            post_counter += 1
            if ev_type == "user.interrupt":
                # Would severely overshoot the 0.4s turn deadline if called synchronously after timeout.
                time.sleep(1.5)
                self._json(200, {"data": [{"id": f"sevt-int-{post_counter}", "type": "user.interrupt"}]})
                return
            uid = f"sevt-u-{post_counter}"
            events.append({"id": uid, "type": "user.message", "content": ev0["content"]})
            self._json(200, {"data": [{"id": uid, "type": "user.message"}]})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    try:
        client = ArkMaHttpClient(
            base_url=f"http://{host}:{port}",
            api_key_env="ARK_API_KEY",
            poll_interval_seconds=0.05,
            environ={"ARK_API_KEY": "plat-secret-123456"},
        )
        base_executor = build_workspace_self_hosted_tool_executor(work_dir=tmp_path)

        for label, executor in (("off", None), ("self_hosted", base_executor)):
            posted_types.clear()
            started = time.monotonic()
            with pytest.raises(ArkMaClientError) as exc_info:
                client.send_turn_events(
                    session_id="sesn-deadline",
                    text=f"poll timeout {label}",
                    timeout_seconds=0.4,
                    tool_executor=executor,
                )
            elapsed = time.monotonic() - started
            assert exc_info.value.failure_kind == "executor_timeout"
            assert posted_types == ["user.message"], f"{label} sent post-deadline interrupt: {posted_types}"
            assert elapsed < 0.85, f"{label} overshot deadline: {elapsed:.3f}s"
    finally:
        server.shutdown()
        server.server_close()


def test_ark_ma_idle_stall_watchdog_resets_on_events_and_interrupts_on_stall() -> None:
    import time
    import pytest
    from loopx.control_plane.turn_driver.ark_ma_http_transport import ArkMaClientError

    posted_types: list[str] = []
    events: list[dict[str, Any]] = []
    post_counter = 0
    turn_start = [0.0]
    mode = ["active"]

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
            parsed = urlparse(self.path)
            parts = [p for p in parsed.path.split("/") if p]
            if len(parts) == 4 and parts[:3] == ["api", "v3", "sessions"]:
                self._json(200, {"id": parts[3], "status": "running"})
                return
            if len(parts) == 5 and parts[:3] == ["api", "v3", "sessions"] and parts[4] == "events":
                if mode[0] == "active" and turn_start[0] > 0:
                    elapsed = time.monotonic() - turn_start[0]
                    for idx, mark in enumerate((0.15, 0.30, 0.45), 1):
                        ev_id = f"sevt-prog-{idx}"
                        if elapsed >= mark and not any(e["id"] == ev_id for e in events):
                            events.append({"id": ev_id, "type": "agent.thinking"})
                    if elapsed >= 0.55 and not any(e["id"] == "sevt-done-active" for e in events):
                        events.append(
                            {"id": "sevt-msg-active", "type": "agent.message", "content": [{"type": "text", "text": "ACTIVE_OK"}]}
                        )
                        events.append(
                            {"id": "sevt-done-active", "type": "session.status_idle", "stop_reason": {"type": "end_turn"}}
                        )
                qs = parse_qs(parsed.query)
                data = list(reversed(events)) if qs.get("order", ["asc"])[0] == "desc" else list(events)
                limit = int(qs.get("limit", ["50"])[0])
                self._json(200, {"data": data[:limit], "next_page": None})
                return
            self._json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            nonlocal post_counter
            length = int(self.headers.get("Content-Length") or "0")
            payload = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            ev0 = payload["events"][0]
            ev_type = ev0["type"]
            posted_types.append(ev_type)
            post_counter += 1
            if ev_type == "user.interrupt":
                self._json(200, {"data": [{"id": f"sevt-int-{post_counter}", "type": "user.interrupt"}]})
                return
            uid = f"sevt-u-{post_counter}"
            turn_start[0] = time.monotonic()
            events.append({"id": uid, "type": "user.message", "content": ev0["content"]})
            self._json(200, {"data": [{"id": uid, "type": "user.message"}]})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    try:
        client = ArkMaHttpClient(
            base_url=f"http://{host}:{port}",
            api_key_env="ARK_API_KEY",
            poll_interval_seconds=0.05,
            environ={"ARK_API_KEY": "plat-secret-123456"},
        )
        res = client.send_turn_events(
            session_id="sesn-idle",
            text="long active turn",
            timeout_seconds=None,
            idle_timeout_seconds=0.35,
        )
        assert any(ev.get("type") == "agent.message" for ev in res)
        assert posted_types == ["user.message"]

        mode[0] = "stall"
        posted_types.clear()
        started = time.monotonic()
        with pytest.raises(ArkMaClientError) as exc_info:
            client.send_turn_events(
                session_id="sesn-idle",
                text="silently hung turn",
                timeout_seconds=None,
                idle_timeout_seconds=0.35,
            )
        elapsed = time.monotonic() - started
        assert exc_info.value.failure_kind == "executor_timeout"
        assert "idle_timeout_seconds" in str(exc_info.value)
        assert posted_types == ["user.message", "user.interrupt"]
        assert elapsed < 1.2, f"stall watchdog took too long: {elapsed:.3f}s"
    finally:
        server.shutdown()
        server.server_close()


def test_ark_ma_self_hosted_auto_interrupts_orphaned_running_turn_before_posting(tmp_path: Path) -> None:
    posted_types: list[str] = []
    events: list[dict[str, Any]] = [
        {"id": "sevt-old-u", "type": "user.message", "created_at": "2026-12-10T15:10:00Z"},
        {"id": "sevt-old-run", "type": "span.model_request_start", "created_at": "2026-12-10T15:10:01Z"},
    ]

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
            parsed = urlparse(self.path)
            parts = [p for p in parsed.path.split("/") if p]
            if len(parts) == 4 and parts[:3] == ["api", "v3", "sessions"]:
                self._json(200, {"id": parts[3], "status": "idle"})
                return
            if len(parts) == 5 and parts[:3] == ["api", "v3", "sessions"] and parts[4] == "events":
                qs = parse_qs(parsed.query)
                data = list(reversed(events)) if qs.get("order", ["asc"])[0] == "desc" else list(events)
                limit = int(qs.get("limit", ["50"])[0])
                self._json(200, {"data": data[:limit], "next_page": None})
                return
            self._json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or "0")
            payload = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            ev0 = payload["events"][0]
            ev_type = ev0["type"]
            posted_types.append(ev_type)
            if ev_type == "user.interrupt":
                events.extend(
                    [
                        {"id": "sevt-int-1", "type": "user.interrupt", "created_at": "2026-12-10T15:13:00Z"},
                        {
                            "id": "sevt-int-idle",
                            "type": "session.status_idle",
                            "stop_reason": {"type": "end_turn"},
                            "created_at": "2026-12-10T15:13:01Z",
                        },
                    ]
                )
                self._json(200, {"data": [{"id": "sevt-int-1", "type": "user.interrupt"}]})
                return
            events.extend(
                [
                    {"id": "sevt-new-u", "type": "user.message", "content": ev0["content"], "created_at": "2026-12-10T15:13:02Z"},
                    {
                        "id": "sevt-new-msg",
                        "type": "agent.message",
                        "content": [{"type": "text", "text": "ORPHAN_CLEARED_OK"}],
                        "created_at": "2026-12-10T15:13:03Z",
                    },
                    {
                        "id": "sevt-new-idle",
                        "type": "session.status_idle",
                        "stop_reason": {"type": "end_turn"},
                        "created_at": "2026-12-10T15:13:04Z",
                    },
                ]
            )
            self._json(200, {"data": [{"id": "sevt-new-u", "type": "user.message"}]})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    try:
        client = ArkMaHttpClient(
            base_url=f"http://{host}:{port}",
            api_key_env="ARK_API_KEY",
            poll_interval_seconds=0.02,
            environ={"ARK_API_KEY": "plat-secret-123456"},
        )
        executor = build_workspace_self_hosted_tool_executor(work_dir=tmp_path)
        out = client.send_turn_events(
            session_id="sesn-orphan-run",
            text="fresh turn after restart",
            timeout_seconds=5.0,
            tool_executor=executor,
        )
        assert any(ev.get("type") == "agent.message" for ev in out)
        assert posted_types == ["user.interrupt", "user.message"]
    finally:
        server.shutdown()
        server.server_close()


def test_preflight_interrupt_respects_short_explicit_deadline(tmp_path: Path) -> None:
    """Slow preflight interrupt ack must stay bounded by the caller's explicit deadline."""
    posted_types: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def _json(self, status: int, body: dict[str, object]) -> None:
            raw = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            try:
                self.wfile.write(raw)
            except OSError:
                pass

        def do_GET(self) -> None:
            self._json(
                200,
                {
                    "data": [
                        {
                            "id": "sevt-orphan-model-req",
                            "type": "span.model_request_start",
                            "created_at": "2026-12-10T15:10:00Z",
                        }
                    ]
                },
            )

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or "0")
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            ev_type = payload["events"][0]["type"]
            posted_types.append(ev_type)
            if ev_type == "user.interrupt":
                time.sleep(0.85)
            self._json(200, {"data": [{"id": "sevt-int-ack", "type": ev_type}]})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    try:
        client = ArkMaHttpClient(
            base_url=f"http://{host}:{port}",
            api_key_env="ARK_API_KEY",
            poll_interval_seconds=0.02,
            environ={"ARK_API_KEY": "plat-secret-123456"},
        )
        executor = build_workspace_self_hosted_tool_executor(work_dir=tmp_path)
        started = time.monotonic()
        with pytest.raises(ArkMaClientError) as exc_info:
            client.send_turn_events(
                session_id="sesn-slow-interrupt",
                text="short deadline turn",
                timeout_seconds=0.40,
                tool_executor=executor,
            )
        elapsed = time.monotonic() - started
        assert exc_info.value.failure_kind == "executor_timeout"
        assert elapsed < 0.70, f"preflight interrupt exceeded caller deadline: {elapsed:.3f}s"
        assert posted_types == ["user.interrupt"]
    finally:
        server.shutdown()
        server.server_close()


def test_preflight_interrupt_honors_sub_100ms_remaining_budget_after_slow_history(
    tmp_path: Path,
) -> None:
    """When history fetch consumes most of the deadline, preflight interrupt must not inflate socket timeout to 100ms."""
    posted_types: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def _json(self, status: int, body: dict[str, object]) -> None:
            raw = json.dumps(body).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            try:
                self.wfile.write(raw)
            except OSError:
                pass

        def do_GET(self) -> None:
            time.sleep(0.39)
            self._json(
                200,
                {
                    "data": [
                        {
                            "id": "sevt-orphan-slow-hist",
                            "type": "span.model_request_start",
                            "created_at": "2026-12-10T15:10:00Z",
                        }
                    ]
                },
            )

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or "0")
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            ev_type = payload["events"][0]["type"]
            posted_types.append(ev_type)
            time.sleep(0.40)
            self._json(200, {"data": [{"id": "sevt-int-late", "type": ev_type}]})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    try:
        client = ArkMaHttpClient(
            base_url=f"http://{host}:{port}",
            api_key_env="ARK_API_KEY",
            poll_interval_seconds=0.02,
            environ={"ARK_API_KEY": "plat-secret-123456"},
        )
        executor = build_workspace_self_hosted_tool_executor(work_dir=tmp_path)
        started = time.monotonic()
        with pytest.raises(ArkMaClientError) as exc_info:
            client.send_turn_events(
                session_id="sesn-sub-100ms",
                text="tight remaining budget turn",
                timeout_seconds=0.43,
                tool_executor=executor,
            )
        elapsed = time.monotonic() - started
        assert exc_info.value.failure_kind == "executor_timeout"
        assert elapsed < 0.48, f"sub-100ms remaining budget inflated to {elapsed:.3f}s"
        assert posted_types == ["user.interrupt"]
    finally:
        server.shutdown()
        server.server_close()


def test_self_hosted_tools_handle_non_utf8_bytes_without_crashing_turn(tmp_path: Path) -> None:
    """Truncated multi-byte UTF-8 in bash/grep and non-UTF-8 files in edit must never raise UnicodeDecodeError."""
    executor = build_workspace_self_hosted_tool_executor(work_dir=tmp_path, read_only=False)

    # 1. bash emitting raw invalid UTF-8 bytes (e.g. head -c splitting a 3-byte CJK char)
    bash_out, bash_err = executor(
        {
            "name": "bash",
            "input": {"command": r"printf 'prefix-\xe4\xb8-suffix'"},
        },
        10.0,
    )
    assert bash_err is False
    assert "prefix-" in bash_out
    assert "\ufffd" in bash_out
    assert "-suffix" in bash_out

    # 2. edit on a binary / non-UTF-8 file returns a typed tool error instead of raising
    bad_file = tmp_path / "binary.dat"
    bad_file.write_bytes(b"hello\xff\xfe\x80world")
    edit_out, edit_err = executor(
        {
            "name": "edit",
            "input": {"file_path": "binary.dat", "old_string": "hello", "new_string": "hi"},
        },
        10.0,
    )
    assert edit_err is True
    assert "failed to read file for edit" in edit_out

    # 3. grep over a directory containing a file with invalid UTF-8 bytes does not raise
    mixed_file = tmp_path / "mixed.txt"
    mixed_file.write_bytes(b"needle-\xe4\xb8-end\n")
    grep_out, grep_err = executor(
        {"name": "grep", "input": {"pattern": "needle", "path": str(mixed_file)}},
        10.0,
    )
    assert grep_err is False
    assert "needle-" in grep_out


@pytest.mark.parametrize("order", ["ascending", "descending"])
@pytest.mark.parametrize("stamp", [None, "2026-12-17T10:00:10Z"])
def test_resume_keeps_pending_tool_pause_beside_prior_terminal_without_distinct_timestamps(
    order: str,
    stamp: str | None,
) -> None:
    """Resume must keep the live tool pause when a prior end_turn shares the page.

    Tied or missing timestamps cannot make that older terminal the current
    turn. The requires_action reference to its tool call is the order signal.
    """
    chronological = [
        {
            "id": "prev-idle",
            "type": "session.status_idle",
            "stop_reason": {"type": "end_turn"},
        },
        {
            "id": "anchor",
            "type": "user.message",
            "content": [{"type": "text", "text": "read the file"}],
        },
        {
            "id": "tool-1",
            "type": "agent.tool_use",
            "name": "read_file",
            "input": {"path": "README.md"},
        },
        {
            "id": "ra-1",
            "type": "session.status_idle",
            "stop_reason": {"type": "requires_action", "event_ids": ["tool-1"]},
        },
    ]
    if stamp is not None:
        chronological = [{**item, "created_at": stamp} for item in chronological]
    page = list(reversed(chronological)) if order == "descending" else list(chronological)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            parts = [part for part in parsed.path.split("/") if part]
            if parts and parts[-1] == "events":
                body = json.dumps({"data": page, "has_more": False}).encode("utf-8")
            else:
                body = json.dumps({"id": "sesn-tied-pause", "status": "running"}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    try:
        client = ArkMaHttpClient(
            base_url=f"http://{host}:{port}/api/v3",
            api_key_env="ARK_API_KEY",
            poll_interval_seconds=0.05,
            environ={"ARK_API_KEY": "test-key"},
        )
        resumed = client.resume_turn_events(
            session_id="sesn-tied-pause",
            anchor_event_id="anchor",
            timeout_seconds=5.0,
        )
    finally:
        server.shutdown()
        server.server_close()

    assert [str(item.get("id") or "") for item in resumed] == ["anchor", "tool-1", "ra-1"]
