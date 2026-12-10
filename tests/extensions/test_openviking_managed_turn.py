"""Real loopback tests for the opt-in OpenViking managed-turn plugin (Vika ownership model)."""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
import time
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

from loopx.capabilities.machine_configuration.store import machine_configuration_store_path
from loopx.extensions.openviking_managed_turn import (
    OPENVIKING_MANAGED_TURN_NAMESPACE,
    OPENVIKING_MANAGED_TURN_SCHEMA,
    OV_MANAGED_TURN_MEMORY_TYPES,
    clear_managed_turn_memory_cache,
    load_effective_openviking_managed_turn_setting,
    normalize_openviking_managed_turn_configuration,
    recall_managed_turn_memory,
    scrub_openviking_environment,
    sync_managed_turn_memory,
)


def _write_machine_config(runtime_root: Path, **overrides: Any) -> None:
    cfg_path = machine_configuration_store_path(runtime_root)
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": "loopx_machine_configuration_v0",
        "namespaces": {
            OPENVIKING_MANAGED_TURN_NAMESPACE: {
                "schema_version": OPENVIKING_MANAGED_TURN_SCHEMA,
                "enabled": True,
                "user_space": "managed_turn",
                "auto_recall": True,
                "auto_sync": True,
                "commit_on_compaction": True,
                "recall_timeout_seconds": 2,
                "sync_timeout_seconds": 3,
                "dedup_turns": 8,
                "recall_max_tokens": 800,
                "score_threshold": 0.45,
                **overrides,
            }
        },
    }
    cfg_path.write_text(json.dumps(payload), encoding="utf-8")


def _write_credentials(runtime_root: Path, *, service_url: str, api_key: str = "ov-secret-key-987654", account_id: str = "acct-1") -> None:
    cred_path = runtime_root / "machine" / "credentials" / "openviking-managed-turn.json"
    cred_path.parent.mkdir(parents=True, exist_ok=True)
    cred_path.write_text(
        json.dumps({"service_url": service_url, "api_key": api_key, "account_id": account_id, "user_id": "owner"}),
        encoding="utf-8",
    )


def test_openviking_managed_turn_default_off_and_config_validation(tmp_path: Path) -> None:
    clear_managed_turn_memory_cache()
    setting = load_effective_openviking_managed_turn_setting(tmp_path)
    assert setting["enabled"] is False
    assert recall_managed_turn_memory(
        runtime_root=tmp_path, goal_id="g-1", agent_id="a-1", epoch="ep-1", query="check architecture notes"
    ) is None
    synced = sync_managed_turn_memory(
        runtime_root=tmp_path,
        goal_id="g-1",
        agent_id="a-1",
        epoch="ep-1",
        turn_key="tk-1",
        inbound_summary="execute task",
        outbound_summary="completed",
    )
    assert synced["status"] == "disabled"

    for bad in (
        {"schema_version": "wrong", "enabled": True},
        {"schema_version": OPENVIKING_MANAGED_TURN_SCHEMA, "enabled": "yes"},
        {"schema_version": OPENVIKING_MANAGED_TURN_SCHEMA, "enabled": True, "unknown_key": 1},
        {"schema_version": OPENVIKING_MANAGED_TURN_SCHEMA, "enabled": True, "recall_timeout_seconds": 0},
        {"schema_version": OPENVIKING_MANAGED_TURN_SCHEMA, "enabled": True, "score_threshold": 1.5},
    ):
        with pytest.raises(ValueError):
            normalize_openviking_managed_turn_configuration(bad)


def test_openviking_managed_turn_loopback_vika_lifecycle_and_fail_open(tmp_path: Path) -> None:
    clear_managed_turn_memory_cache()
    recorded: dict[str, list[Any]] = {
        "sessions": [],
        "messages": [],
        "commits": [],
        "searches": [],
        "ls": [],
    }
    mode = ["ok"]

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
            assert self.headers.get("X-API-Key") == "ov-secret-key-987654"
            if mode[0] == "html":
                body = b"<html><body>SSO Login</body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if mode[0] == "slow":
                time.sleep(1.8)
            parsed = urlparse(self.path)
            if parsed.path == "/health":
                self._json(200, {"status": "ok", "auth_mode": "api_key", "account_id": self.headers.get("X-OpenViking-Account") or "acct-1", "user_id": "owner"})
                return
            qs = parse_qs(parsed.query)
            uri = (qs.get("uri") or [""])[0]
            if parsed.path == "/api/v1/fs/ls":
                recorded["ls"].append(uri)
                self._json(200, {"result": [{"uri": f"{uri}/delivery-style.md", "isDir": False}]})
                return
            if parsed.path == "/api/v1/content/read":
                self._json(200, {"result": "Report key deliverables concisely in the main group."})
                return
            self._json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            assert self.headers.get("X-API-Key") == "ov-secret-key-987654"
            if mode[0] == "error500":
                self._json(500, {"error": "internal error ov-secret-key-987654"})
                return
            if mode[0] == "slow":
                time.sleep(1.8)
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            parsed = urlparse(self.path)
            if parsed.path == "/api/v1/sessions":
                recorded["sessions"].append(body)
                self._json(200, {"result": {"session_id": body["session_id"]}})
                return
            if parsed.path.endswith("/messages"):
                recorded["messages"].append((parsed.path, body))
                self._json(200, {"result": {"ok": True}})
                return
            if parsed.path.endswith("/commit"):
                recorded["commits"].append((parsed.path, body))
                self._json(200, {"result": {"committed": True}})
                return
            if parsed.path == "/api/v1/search/search":
                recorded["searches"].append(body)
                self._json(
                    200,
                    {
                        "result": {
                            "entries": [
                                {
                                    "uri": "viking://user/memories/events/e1.md",
                                    "abstract": "Prior benchmark confirmed -73% warm delta bytes.",
                                }
                            ]
                        }
                    },
                )
                return
            self._json(404, {"error": "not found"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    try:
        _write_machine_config(tmp_path, recall_timeout_seconds=1)
        _write_credentials(tmp_path, service_url=f"http://{host}:{port}")

        # 1. Sync Turn 1: creates OV epoch session with Vika memory_types (profile/entities/events only) and appends user+assistant.
        s1 = sync_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="goal-alpha",
            agent_id="worker-1",
            epoch="epoch-1",
            turn_key="tk-1",
            inbound_summary="Run offline parity benchmark",
            outbound_summary="result_kind=validated_progress Delta reduced prompt bytes by 73%.",
            compacted=False,
        )
        assert s1["status"] == "synced"
        assert s1["appended"] == 2
        assert s1["committed"] is False
        assert len(recorded["sessions"]) == 1
        assert recorded["sessions"][0]["memory_policy"]["memory_types"] == list(OV_MANAGED_TURN_MEMORY_TYPES)
        assert "preferences" not in recorded["sessions"][0]["memory_policy"]["memory_types"]
        assert "soul" not in recorded["sessions"][0]["memory_policy"]["memory_types"]
        assert "identity" not in recorded["sessions"][0]["memory_policy"]["memory_types"]
        assert all("peer_id" not in msg for _, msg in recorded["messages"])

        # Idempotent retry for same turn_key does not duplicate messages.
        s1_dup = sync_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="goal-alpha",
            agent_id="worker-1",
            epoch="epoch-1",
            turn_key="tk-1",
            inbound_summary="Run offline parity benchmark",
            outbound_summary="duplicate",
        )
        assert s1_dup["status"] == "deduped"
        assert s1_dup["appended"] == 0
        assert len(recorded["messages"]) == 2

        # 2. Pre-turn recall binds to created OV session_id (server-side dedup) + caches owner preferences.
        r1 = recall_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="goal-alpha",
            agent_id="worker-1",
            epoch="epoch-1",
            query="Check warm delta prompt reduction results",
        )
        assert r1 is not None and r1["status"] == "recalled"
        assert r1["ov_session_id"] == s1["ov_session_id"]
        assert r1["owner_preference_count"] == 1
        assert r1["entry_count"] == 1
        assert "never overrides LoopX Goal authority" in r1["prompt_block"]
        assert "delivery-style.md" in r1["prompt_block"]
        assert "ov-secret-key-987654" not in r1["prompt_block"]
        assert recorded["searches"][0]["mode"] == "context"
        assert recorded["searches"][0]["session_id"] == s1["ov_session_id"]
        assert recorded["searches"][0]["dedup_turns"] == 8
        assert recorded["searches"][0]["query_expansion"] == "off"

        # Second recall reuses cached owner preferences (no extra /fs/ls call).
        r2 = recall_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="goal-alpha",
            agent_id="worker-1",
            epoch="epoch-1",
            query="Check warm delta prompt reduction results again",
        )
        assert r2 is not None and r2["owner_preference_count"] == 1
        assert len(recorded["ls"]) == 1

        # 3. Compaction triggers final commit (keep_recent_count=0); new epoch creates a fresh OV session.
        s2 = sync_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="goal-alpha",
            agent_id="worker-1",
            epoch="epoch-1",
            turn_key="tk-2",
            inbound_summary="Compact epoch",
            outbound_summary="Compacted cleanly",
            compacted=True,
        )
        assert s2["committed"] is True
        assert recorded["commits"][-1][1] == {"keep_recent_count": 0}

        s3 = sync_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="goal-alpha",
            agent_id="worker-1",
            epoch="epoch-2",
            turn_key="tk-3",
            inbound_summary="New epoch task",
            outbound_summary="New epoch result",
        )
        assert s3["ov_session_id"] != s1["ov_session_id"]
        assert len(recorded["sessions"]) == 2

        # 4. Fail-open on HTML gateway page, HTTP 500, and timeout (never raises).
        clear_managed_turn_memory_cache()
        mode[0] = "html"
        assert recall_managed_turn_memory(
            runtime_root=tmp_path, goal_id="goal-alpha", agent_id="worker-1", epoch="epoch-2", query="query html"
        ) is None

        mode[0] = "error500"
        s_err = sync_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="goal-alpha",
            agent_id="worker-1",
            epoch="epoch-2",
            turn_key="tk-err",
            inbound_summary="err",
            outbound_summary="err",
        )
        assert s_err["status"] == "unavailable"

        mode[0] = "slow"
        started = time.monotonic()
        assert recall_managed_turn_memory(
            runtime_root=tmp_path, goal_id="goal-alpha", agent_id="worker-1", epoch="epoch-2", query="slow query"
        ) is None
        assert time.monotonic() - started < 2.2

        # 5. Inner-runtime OV isolation scrubs ambient OPENVIKING_* env vars.
        cleaned = scrub_openviking_environment(
            {"PATH": "/usr/bin", "OPENVIKING_API_KEY": "secret", "OPENVIKING_CONFIG_FILE": "/tmp/ov.conf"}
        )
        assert cleaned == {"PATH": "/usr/bin"}
    finally:
        server.shutdown()
        server.server_close()
