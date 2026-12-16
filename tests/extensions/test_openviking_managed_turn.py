"""Real loopback HTTP tests for the opt-in OpenViking turn-memory extension."""
from __future__ import annotations

import errno
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import threading
import time
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest

from loopx.capabilities.machine_configuration.store import machine_configuration_store_path
from loopx.capabilities.turn_context import attach_turn_context, configured_post_settlement
from loopx.cli_commands.quota_reward_memory import attach_reward_memory_ingest_after_spend
from loopx.control_plane.turn_driver.post_settlement import recover_post_settlement
from loopx.extensions.lark.private_json import write_private_json_atomic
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
from loopx.extensions.openviking_managed_turn import runtime as ov_runtime
from loopx.extensions.openviking_managed_turn.runtime import _epoch_state_path
from loopx.extensions.openviking_managed_turn.transport import (
    OpenVikingManagedTurnClient,
    OpenVikingTransportError,
)
from loopx.extensions.openviking_managed_turn.turn_hooks import _extract_turn_query
from loopx.file_lock import exclusive_file_lock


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
                "score_threshold_percent": 45,
                **overrides,
            }
        },
    }
    cfg_path.write_text(json.dumps(payload), encoding="utf-8")


def _write_credentials(
    runtime_root: Path,
    *,
    service_url: str,
    api_key: str = "ov-secret-key-987654",
    account_id: str = "acct-1",
) -> None:
    cred_path = runtime_root / "machine" / "credentials" / "openviking-managed-turn.json"
    cred_path.parent.mkdir(parents=True, exist_ok=True)
    cred_path.write_text(
        json.dumps(
            {
                "service_url": service_url,
                "api_key": api_key,
                "account_id": account_id,
                "user_id": "owner",
            }
        ),
        encoding="utf-8",
    )


def test_openviking_managed_turn_default_off_and_config_validation(tmp_path: Path) -> None:
    clear_managed_turn_memory_cache()
    setting = load_effective_openviking_managed_turn_setting(tmp_path)
    assert setting["enabled"] is False
    assert (
        recall_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-1",
            agent_id="a-1",
            epoch="ep-1",
            query="check architecture notes",
        )
        is None
    )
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
    assert synced["external_writes_performed"] is False

    for bad in (
        {"schema_version": "wrong", "enabled": True},
        {"schema_version": OPENVIKING_MANAGED_TURN_SCHEMA, "enabled": "yes"},
        {"schema_version": OPENVIKING_MANAGED_TURN_SCHEMA, "enabled": True, "unknown_key": 1},
        {
            "schema_version": OPENVIKING_MANAGED_TURN_SCHEMA,
            "enabled": True,
            "recall_timeout_seconds": 0,
        },
        {
            "schema_version": OPENVIKING_MANAGED_TURN_SCHEMA,
            "enabled": True,
            "score_threshold_percent": 150,
        },
        {
            "schema_version": OPENVIKING_MANAGED_TURN_SCHEMA,
            "enabled": True,
            "score_threshold_percent": True,
        },
    ):
        with pytest.raises(ValueError):
            normalize_openviking_managed_turn_configuration(bad)


def test_openviking_managed_turn_loopback_lifecycle_and_fail_open(tmp_path: Path) -> None:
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
                self._json(
                    200,
                    {
                        "status": "ok",
                        "auth_mode": "api_key",
                        "account_id": self.headers.get("X-OpenViking-Account") or "acct-1",
                        "user_id": "owner",
                    },
                )
                return
            qs = parse_qs(parsed.query)
            uri = (qs.get("uri") or [""])[0]
            if parsed.path == "/api/v1/fs/ls":
                recorded["ls"].append(uri)
                self._json(
                    200,
                    {"result": [{"uri": f"{uri}/delivery-style.md", "isDir": False}]},
                )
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
                                    "uri": "viking://user/owner/memories/events/e1.md",
                                    "category": "events",
                                    "score": 0.78,
                                    "detail": "full",
                                    "text": "Prior benchmark confirmed -73% warm delta bytes.",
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

        # 1. Sync Turn 1: creates OpenViking epoch session restricted to factual work categories.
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
        assert recorded["sessions"][0]["memory_policy"]["memory_types"] == list(
            OV_MANAGED_TURN_MEMORY_TYPES
        )
        assert "preferences" not in recorded["sessions"][0]["memory_policy"]["memory_types"]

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
        assert s1_dup["external_writes_performed"] is False
        assert len(recorded["messages"]) == 2

        # 2. Pre-turn recall binds to created session_id (server-side dedup) + caches owner preferences.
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
        assert recorded["searches"][0]["score_threshold"] == 0.45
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
        assert recorded["ls"] == ["viking://user/owner/memories/preferences"]

        # 3. Compaction triggers final commit (keep_recent_count=0); new epoch creates a fresh session.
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
        assert (
            recall_managed_turn_memory(
                runtime_root=tmp_path,
                goal_id="goal-alpha",
                agent_id="worker-1",
                epoch="epoch-2",
                query="query html",
            )
            is None
        )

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
        assert s_err["status"] == "provider_unavailable"
        assert "ov-secret-key-987654" not in json.dumps(s_err)

        mode[0] = "slow"
        started = time.monotonic()
        assert (
            recall_managed_turn_memory(
                runtime_root=tmp_path,
                goal_id="goal-alpha",
                agent_id="worker-1",
                epoch="epoch-2",
                query="slow query",
            )
            is None
        )
        assert time.monotonic() - started < 2.2

        # 5. Inner-runtime isolation scrubs ambient OPENVIKING_* env vars.
        cleaned = scrub_openviking_environment(
            {
                "PATH": "/usr/bin",
                "OPENVIKING_API_KEY": "secret",
                "OPENVIKING_CONFIG_FILE": "/tmp/ov.conf",
            }
        )
        assert cleaned == {"PATH": "/usr/bin"}
    finally:
        server.shutdown()
        server.server_close()


def test_openviking_plugin_unifies_turn_context_post_settlement_and_quota_spend(
    tmp_path: Path,
) -> None:
    clear_managed_turn_memory_cache()
    seen_sessions: list[str] = []
    seen_messages: list[tuple[str, dict[str, Any]]] = []
    seen_searches: list[dict[str, Any]] = []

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
            if parsed.path == "/health":
                self._json(200, {"status": "ok", "account_id": "acct-unified", "user_id": "owner"})
                return
            if parsed.path == "/api/v1/fs/ls":
                self._json(200, {"result": []})
                return
            self._json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            parsed = urlparse(self.path)
            if parsed.path == "/api/v1/sessions":
                seen_sessions.append(str(body["session_id"]))
                self._json(200, {"result": {"session_id": body["session_id"]}})
                return
            if parsed.path.endswith("/messages"):
                seen_messages.append((parsed.path, body))
                self._json(200, {"result": {"ok": True}})
                return
            if parsed.path == "/api/v1/search/search":
                seen_searches.append(body)
                self._json(
                    200,
                    {
                        "result": {
                            "entries": [
                                {
                                    "uri": "viking://user/owner/memories/events/q1.md",
                                    "category": "events",
                                    "score": 0.81,
                                    "detail": "full",
                                    "text": "Unified memory hit.",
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
        _write_machine_config(tmp_path)
        _write_credentials(tmp_path, service_url=f"http://{host}:{port}", account_id="acct-unified")
        registry_path = tmp_path / "registry.json"
        registry_path.write_text(json.dumps({"goals": {}}), encoding="utf-8")

        # 1. Quota spend syncs into the shared quota:<goal>:<agent> OpenViking session.
        # Missing external_delivery must fail closed with zero OpenViking session/message writes.
        missing_delivery_payload: dict[str, Any] = {"ok": True}
        readback_missing_delivery = SimpleNamespace(
            identity=SimpleNamespace(
                value=SimpleNamespace(
                    goal_id="g-uni",
                    agent_id="a-uni",
                    todo_id="todo_1",
                    turn_instance_id="turn_q1",
                    effect_id="eff_q1",
                )
            ),
            writeback_event={"summary": "Finished attached quota milestone.", "details": {}},
            writeback=SimpleNamespace(failure=None),
            spend=SimpleNamespace(failure=None),
        )
        attach_reward_memory_ingest_after_spend(
            missing_delivery_payload,
            execute=True,
            runtime_root=tmp_path,
            registry_path=registry_path,
            readback=readback_missing_delivery,  # type: ignore[arg-type]
        )
        assert "openviking_memory_sync" not in missing_delivery_payload
        assert seen_sessions == []

        spend_payload: dict[str, Any] = {"ok": True}
        readback = SimpleNamespace(
            identity=SimpleNamespace(
                value=SimpleNamespace(
                    goal_id="g-uni",
                    agent_id="a-uni",
                    todo_id="todo_1",
                    turn_instance_id="turn_q1",
                    effect_id="eff_q1",
                )
            ),
            writeback_event={"summary": "Finished attached quota milestone.", "details": {}},
            writeback=SimpleNamespace(failure=None),
            spend=SimpleNamespace(failure=None),
            external_delivery={
                "schema_version": "refresh_external_delivery_v0",
                "authorized": True,
                "reason": "legacy_per_call",
                "error_code": None,
            },
        )
        attach_reward_memory_ingest_after_spend(
            spend_payload,
            execute=True,
            runtime_root=tmp_path,
            registry_path=registry_path,
            readback=readback,  # type: ignore[arg-type]
        )
        assert spend_payload["openviking_memory_sync"]["status"] == "synced"
        quota_ov_sid = spend_payload["openviking_memory_sync"]["ov_session_id"]
        assert seen_sessions == [quota_ov_sid]

        # 2. Quota should-run / turn plan recalls from that exact OpenViking session via attach_turn_context.
        plan_payload: dict[str, Any] = {
            "selected_todo": {"todo_id": "todo_2", "title": "Follow up on unified milestone"},
        }
        attach_turn_context(
            plan_payload,
            registry_path=registry_path,
            goal_id="g-uni",
            agent_id="a-uni",
            decision=plan_payload,
            turn_instance_id="turn_q2",
            runtime_root=tmp_path,
            context_strategy_config={"mode": "off"},
            research_mode_config={"enabled": False},
        )
        assert seen_searches and seen_searches[-1]["session_id"] == quota_ov_sid
        assert plan_payload.get("openviking_memory", {}).get("status") == "recalled"
        assert "Unified memory hit." in str(
            plan_payload.get("openviking_memory", {}).get("advisory_recall") or ""
        )

        # 3. Managed turn run-once post-settlement syncs into its native_session_id OpenViking epoch.
        turn_plan = {
            "turn_key": "tk-managed-1",
            "session": {"native_session_id": "native-sess-99"},
            "work_contract": {"primary_action": "Execute managed turn work"},
        }
        post = configured_post_settlement(
            turn_plan,
            registry_path=registry_path,
            goal_id="g-uni",
            agent_id="a-uni",
            runtime_root=tmp_path,
            context_strategy_config={"mode": "off"},
            research_mode_config={"enabled": False},
        )
        assert post is not None
        receipt = post(
            turn_plan,
            {
                "turn_key": "tk-managed-1",
                "result_kind": "validated_progress",
                "summary": "Managed turn complete.",
            },
            {},
        )
        ov_hook_receipt = receipt["results"]["openviking-managed-turn.settlement"]
        assert ov_hook_receipt["status"] == "synced"
        assert receipt["external_writes_performed"] is True
        assert ov_hook_receipt["ov_session_id"] != quota_ov_sid
    finally:
        server.shutdown()
        server.server_close()


def test_openviking_sync_partial_503_recovery_commit_failure_and_lost_response_halt(
    tmp_path: Path,
) -> None:
    """Partial 503 retries only the missing step; lost responses after commit halt automatic replay."""
    clear_managed_turn_memory_cache()
    create_calls = [0]
    recorded_roles: list[str] = []
    recorded_keys: list[str | None] = []
    fail_first_assistant = [True]
    fail_first_commit = [False]
    drop_after_commit_next_user = [False]

    class PartialFaultHandler(BaseHTTPRequestHandler):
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
            if urlparse(self.path).path == "/health":
                self._json(200, {"status": "ok", "account_id": "acct-fault", "user_id": "owner"})
                return
            self._json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            parsed = urlparse(self.path)
            if parsed.path == "/api/v1/sessions":
                create_calls[0] += 1
                self._json(200, {"result": {"session_id": body["session_id"]}})
                return
            if parsed.path.endswith("/messages"):
                role = str(body.get("role") or "")
                if role == "assistant" and fail_first_assistant[0]:
                    fail_first_assistant[0] = False
                    self._json(503, {"error": "transient backend overload"})
                    return
                recorded_roles.append(role)
                recorded_keys.append(self.headers.get("X-Idempotency-Key"))
                if role == "user" and drop_after_commit_next_user[0]:
                    drop_after_commit_next_user[0] = False
                    self.close_connection = True
                    return
                self._json(200, {"result": {"ok": True}})
                return
            if parsed.path.endswith("/commit"):
                if fail_first_commit[0]:
                    fail_first_commit[0] = False
                    self._json(503, {"error": "commit temporarily unavailable"})
                    return
                self._json(200, {"result": {"committed": True}})
                return
            self._json(404, {"error": "not found"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), PartialFaultHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    host, port = server.server_address
    try:
        _write_machine_config(tmp_path)
        _write_credentials(tmp_path, service_url=f"http://{host}:{port}", account_id="acct-fault")
        registry_path = tmp_path / "registry.json"
        registry_path.write_text(json.dumps({"goals": {}}), encoding="utf-8")

        # Case 1: create_session + user succeed, assistant gets 503 -> recover_post_settlement replays ONLY assistant.
        plan = {
            "turn_key": "tk-partial-1",
            "session": {"native_session_id": "ep-fault"},
            "work_contract": {"primary_action": "First step succeeds"},
        }
        host_result = {
            "turn_key": "tk-partial-1",
            "result_kind": "validated_progress",
            "summary": "Second step fails with 503 first time",
        }
        post = configured_post_settlement(
            plan,
            registry_path=registry_path,
            goal_id="g-fault",
            agent_id="a-fault",
            runtime_root=tmp_path,
            context_strategy_config={"mode": "off"},
            research_mode_config={"enabled": False},
        )
        assert post is not None
        first_dispatch = post(plan, host_result, {})
        first = first_dispatch["results"]["openviking-managed-turn.settlement"]
        assert first["status"] == "provider_unavailable"
        assert first["appended"] == 1
        assert first["external_writes_performed"] is True
        assert first_dispatch["status"] == "runtime_unavailable"
        assert create_calls[0] == 1
        assert recorded_roles == ["user"]

        recovered = recover_post_settlement(
            plan=plan,
            post_settlement=post,
            journal={
                "status": "committed",
                "host_result": host_result,
                "post_settlement": first_dispatch,
            },
        )
        retry = recovered["post_settlement_recovery"]["results"][
            "openviking-managed-turn.settlement"
        ]
        assert retry["status"] == "synced"
        assert retry["appended"] == 1
        assert create_calls[0] == 1, "session creation must not be replayed after commit"
        assert recorded_roles == ["user", "assistant"], f"duplicate write detected: {recorded_roles}"
        assert all(isinstance(k, str) and len(k) == 24 for k in recorded_keys)

        # Case 2: messages append cleanly, then compaction commit returns 503 -> preserves external_writes_performed=True.
        recorded_roles.clear()
        fail_first_commit[0] = True
        commit_fail = sync_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-fault",
            agent_id="a-fault",
            epoch="ep-fault",
            turn_key="tk-commit-503",
            inbound_summary="Turn before compaction",
            outbound_summary="Compacted summary",
            compacted=True,
        )
        assert commit_fail["status"] == "provider_unavailable"
        assert commit_fail["appended"] == 2
        assert commit_fail["committed"] is False
        assert commit_fail["external_writes_performed"] is True
        assert recorded_roles == ["user", "assistant"]

        commit_retry = sync_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-fault",
            agent_id="a-fault",
            epoch="ep-fault",
            turn_key="tk-commit-503",
            inbound_summary="Turn before compaction",
            outbound_summary="Compacted summary",
            compacted=True,
        )
        assert commit_retry["status"] == "synced"
        assert commit_retry["appended"] == 0
        assert commit_retry["committed"] is True
        assert recorded_roles == ["user", "assistant"]

        # Case 3: upstream commits user message and drops connection before replying ->
        # status is uncertain_pending and subsequent retry refuses blind replay.
        recorded_roles.clear()
        drop_after_commit_next_user[0] = True
        ambiguous = sync_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-fault",
            agent_id="a-fault",
            epoch="ep-fault",
            turn_key="tk-lost-resp-2",
            inbound_summary="Upstream commits then drops response",
            outbound_summary="Should never run while user write is uncertain",
        )
        assert ambiguous["status"] == "uncertain_pending"
        assert ambiguous["external_writes_performed"] is None
        assert recorded_roles == ["user"]

        replay = sync_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-fault",
            agent_id="a-fault",
            epoch="ep-fault",
            turn_key="tk-lost-resp-2",
            inbound_summary="Upstream commits then drops response",
            outbound_summary="Should never run while user write is uncertain",
        )
        assert replay["status"] == "uncertain_pending"
        assert replay["external_writes_performed"] is None
        assert recorded_roles == ["user"], "must not blindly replay after ambiguous lost response"
    finally:
        server.shutdown()
        server.server_close()


def test_openviking_recall_supports_v058_text_entries_and_user_scoped_preferences(
    tmp_path: Path,
) -> None:
    """OpenViking 0.5.8 mode=context returns entry['text'] and user-scoped preference URIs."""
    clear_managed_turn_memory_cache()
    _write_machine_config(tmp_path)

    class _FakeV058Client:
        user_id = "worker-alpha"

        def resolve_namespace(self, *, timeout_seconds: float = 3.0) -> str:
            return "ns-v058"

        def list_uris(self, uri: str, *, timeout_seconds: float = 3.0) -> list[str]:
            assert uri == "viking://user/worker-alpha/memories/preferences"
            return ["viking://user/worker-alpha/memories/preferences/owner/reporting.md"]

        def read_content(self, uri: str, *, timeout_seconds: float = 3.0) -> str | None:
            if uri.endswith("/reporting.md"):
                return "Report key deliverables in main Lark group."
            return None

        def search_context(
            self,
            query: str,
            *,
            session_id: str | None = None,
            score_threshold: float = 0.45,
            max_tokens: int = 800,
            dedup_turns: int = 8,
            timeout_seconds: float = 3.0,
        ) -> list[dict[str, Any]]:
            return [
                {
                    "uri": "viking://user/worker-alpha/memories/events/2026/12/10",
                    "category": "events",
                    "score": 0.77,
                    "detail": "overview",
                    "text": "# 10\n\n## Directory navigation\n\n- [item](./item.md)",
                },
                {
                    "uri": "viking://user/worker-alpha/memories/events/2026/12/10/item.md",
                    "category": "events",
                    "score": 0.76,
                    "detail": "full",
                    "text": "# Summary\nSwitched LoopX OpenViking integration from PR #10819 to PR #10828.",
                },
            ]

    recalled = recall_managed_turn_memory(
        runtime_root=tmp_path,
        goal_id="g-v058",
        agent_id="a-v058",
        epoch="ep-v058",
        query="PR 10828 OpenViking reporting standing rules",
        client=_FakeV058Client(),  # type: ignore[arg-type]
    )
    assert recalled is not None
    assert recalled["status"] == "recalled"
    assert recalled["user_id"] == "worker-alpha"
    assert recalled["memories_root"] == "viking://user/worker-alpha/memories"
    assert recalled["owner_preference_count"] == 1
    assert recalled["entry_count"] == 2
    block = recalled["prompt_block"]
    assert "Report key deliverables in main Lark group." in block
    assert "Switched LoopX OpenViking integration from PR #10819 to PR #10828." in block
    assert "## Directory navigation" not in block


def test_v058_recursive_list_uris_walks_date_tree_and_skips_dotfiles(monkeypatch) -> None:
    from loopx.extensions.openviking_managed_turn.transport import OpenVikingManagedTurnClient

    client = OpenVikingManagedTurnClient(
        service_url="http://127.0.0.1:1933",
        account_id="default",
        user_id="agent-alpha",
    )
    assert client.memories_root_uri == "viking://user/agent-alpha/memories"
    tree = {
        "viking://user/agent-alpha/memories/events": [
            {"uri": "viking://user/agent-alpha/memories/events/2026", "isDir": True},
            {"uri": "viking://user/agent-alpha/memories/events/.overview.md", "isDir": False},
        ],
        "viking://user/agent-alpha/memories/events/2026": [
            {"uri": "viking://user/agent-alpha/memories/events/2026/12", "isDir": True},
        ],
        "viking://user/agent-alpha/memories/events/2026/12": [
            {"uri": "viking://user/agent-alpha/memories/events/2026/12/11", "isDir": True},
        ],
        "viking://user/agent-alpha/memories/events/2026/12/11": [
            {"uri": "viking://user/agent-alpha/memories/events/2026/12/11/.abstract.md", "isDir": False},
            {"uri": "viking://user/agent-alpha/memories/events/2026/12/11/event_a.md", "isDir": False},
        ],
    }

    def _fake_request(_method: str, path: str, **_kwargs):
        import urllib.parse

        uri = urllib.parse.unquote(path.split("uri=", 1)[1])
        return {"status": "ok", "result": tree.get(uri, [])}

    monkeypatch.setattr(client, "_request_json", _fake_request)
    assert client.list_uris("viking://user/agent-alpha/memories/events", recursive=False) == []
    assert client.list_uris("viking://user/agent-alpha/memories/events", recursive=True, max_depth=3) == [
        "viking://user/agent-alpha/memories/events/2026/12/11/event_a.md"
    ]


def test_v058_sync_synthesizes_user_message_to_avoid_no_writable_target(tmp_path: Path) -> None:
    _write_machine_config(tmp_path)
    appended_roles: list[str] = []

    class _StubClient:
        user_id = "agent-alpha"
        memories_root_uri = "viking://user/agent-alpha/memories"

        def resolve_namespace(self, *, timeout_seconds: float = 1.5) -> str:
            return "ns-alpha"

        def create_session(self, *_args, **_kwargs):
            return {"session_id": "s1"}

        def append_message(self, _sid: str, *, role: str, content: str, **_kwargs):
            appended_roles.append(role)
            return {"ok": True}

        def commit_session(self, *_args, **_kwargs):
            return {"ok": True}

    res = sync_managed_turn_memory(
        runtime_root=tmp_path,
        goal_id="goal-x",
        agent_id="agent-alpha",
        epoch="ep-x",
        turn_key="tk-assistant-only",
        inbound_summary="",
        outbound_summary="Completed work-lane triage without a Todo.",
        client=_StubClient(),  # type: ignore[arg-type]
    )
    assert res["status"] == "synced"
    assert res["user_id"] == "agent-alpha"
    assert res["memories_root"] == "viking://user/agent-alpha/memories"
    assert appended_roles == ["user", "assistant"]


def test_lark_steering_closeout_syncs_turn_to_openviking_fail_open(tmp_path: Path, monkeypatch) -> None:
    from loopx.extensions.lark.managed_inbox_steering import _sync_steering_turn_to_openviking
    from loopx.extensions.openviking_managed_turn import runtime as ov_runtime

    _write_machine_config(tmp_path, enabled=True, auto_sync=True)
    calls: list[dict[str, object]] = []

    def _fake_sync(**kwargs):
        calls.append(kwargs)
        return {"status": "synced"}

    monkeypatch.setattr(ov_runtime, "sync_managed_turn_memory", _fake_sync)
    _sync_steering_turn_to_openviking(
        runtime_root=tmp_path,
        session={"session_id": "sess-1", "goal_id": "goal-a", "agent_id": "agent-a"},
        turn={"turn_id": "turn-1", "message": "Please prioritize the release audit."},
        answer_text="Prioritized the release audit and updated the plan.",
    )
    assert len(calls) == 1
    assert calls[0]["goal_id"] == "goal-a"
    assert calls[0]["agent_id"] == "agent-a"
    assert calls[0]["epoch"] == "steering:sess-1"
    assert calls[0]["turn_key"] == "lark_steering:sess-1:turn-1"
    assert calls[0]["compacted"] is False
    assert calls[0]["commit_immediately"] is True

    def _boom(**_kwargs):
        raise RuntimeError("openviking_down")

    monkeypatch.setattr(ov_runtime, "sync_managed_turn_memory", _boom)
    _sync_steering_turn_to_openviking(
        runtime_root=tmp_path,
        session={"session_id": "sess-1", "goal_id": "goal-a", "agent_id": "agent-a"},
        turn={"turn_id": "turn-2", "message": "Follow up"},
        answer_text="Done",
    )


def test_agent_preference_remember_execute_syncs_and_commits_to_openviking(tmp_path: Path, monkeypatch) -> None:
    from loopx.capabilities.semantic_preference import agent_preferences as pref_mod
    from loopx.extensions.openviking_managed_turn import runtime as ov_runtime

    calls: list[dict[str, object]] = []

    def _fake_sync(**kwargs):
        calls.append(kwargs)
        return {"status": "synced", "committed": True}

    monkeypatch.setattr(ov_runtime, "sync_managed_turn_memory", _fake_sync)
    monkeypatch.setattr(
        pref_mod,
        "load_goal_from_registry",
        lambda _reg, _gid: {"repo": str(tmp_path), "state_file": "ACTIVE_GOAL_STATE.md", "goal_instance_id": "gi-1"},
    )
    monkeypatch.setattr(pref_mod, "registered_agent_ids_for_goal", lambda _g: ["agent-a"])

    # Preview (execute=False) must not sync to OpenViking
    monkeypatch.setattr(
        pref_mod,
        "effect_runtime_result",
        lambda _op, _req: {"ok": True, "status": "preview", "revision": "rev-0"},
    )
    preview = pref_mod.agent_preferences(
        registry_path=tmp_path / "registry.json",
        runtime_root=tmp_path,
        goal_id="goal-a",
        agent_id="agent-a",
        action="remember",
        execute=False,
        key="report.style",
        statement="Keep progress summaries concise.",
    )
    assert preview["status"] == "preview"
    assert calls == []

    # Applied (execute=True) must sync with compacted=True to trigger immediate commit_session
    _write_machine_config(tmp_path, enabled=True, auto_sync=True)
    monkeypatch.setattr(
        pref_mod,
        "effect_runtime_result",
        lambda _op, _req: {"ok": True, "status": "applied", "revision": "rev-1"},
    )
    applied = pref_mod.agent_preferences(
        registry_path=tmp_path / "registry.json",
        runtime_root=tmp_path,
        goal_id="goal-a",
        agent_id="agent-a",
        action="remember",
        execute=True,
        key="report.style",
        statement="Keep progress summaries concise.",
        source_quote="Please keep summaries concise.",
    )
    assert applied["status"] == "applied"
    assert len(calls) == 1
    assert calls[0]["epoch"] == "preferences"
    assert calls[0]["turn_key"] == "agent_preference:remember:report.style:rev-1"
    assert calls[0]["compacted"] is True
    assert "Keep progress summaries concise." in str(calls[0]["inbound_summary"])


def test_openviking_per_agent_user_id_isolation(tmp_path: Path) -> None:
    from loopx.extensions.openviking_managed_turn.config import (
        load_openviking_managed_turn_credentials,
    )
    from loopx.extensions.openviking_managed_turn.runtime import _build_client

    cred_path = tmp_path / "machine" / "credentials" / "openviking-managed-turn.json"
    cred_path.parent.mkdir(parents=True, exist_ok=True)
    cred_path.write_text(
        json.dumps({
            "service_url": "http://127.0.0.1:1933",
            "account_id": "default",
            "user_id": "default-shared-user",
            "agent_user_ids": {
                "agent-one": "tenant-one",
                "agent-two": "tenant-two",
            },
        }),
        encoding="utf-8",
    )
    loaded = load_openviking_managed_turn_credentials(tmp_path)
    assert loaded is not None
    assert loaded["agent_user_ids"] == {"agent-one": "tenant-one", "agent-two": "tenant-two"}

    c1 = _build_client(tmp_path, None, agent_id="agent-one")
    c2 = _build_client(tmp_path, None, agent_id="agent-two")
    c_fallback = _build_client(tmp_path, None, agent_id="agent-other")
    assert c1 is not None and c1.user_id == "tenant-one"
    assert c2 is not None and c2.user_id == "tenant-two"
    assert c_fallback is not None and c_fallback.user_id == "default-shared-user"


def test_openviking_search_context_filters_cross_tenant_uris_and_dotfiles() -> None:
    from loopx.extensions.openviking_managed_turn.transport import (
        OpenVikingManagedTurnClient,
        filter_tenant_recall_entries,
    )

    mixed = [
        {"uri": "viking://user/tenant-one/memories/events/2026/12/12/own.md", "summary": "own"},
        {"uri": "viking://user/tenant-two/memories/events/2026/12/12/bleed.md", "summary": "bleed"},
        {"uri": "viking://user/tenant-one/memories/events/2026/12/12/.overview.md", "summary": "index"},
        {"uri": "viking://resources/shared/guide.md", "summary": "shared"},
    ]
    kept = filter_tenant_recall_entries(mixed, user_id="tenant-one")
    assert [item["uri"] for item in kept] == [
        "viking://user/tenant-one/memories/events/2026/12/12/own.md",
        "viking://resources/shared/guide.md",
    ]

    client = OpenVikingManagedTurnClient(service_url="http://127.0.0.1:1933", user_id="tenant-one")
    client._request_json = lambda *args, **kwargs: {"result": {"entries": mixed}}  # type: ignore[method-assign]
    recalled = client.search_context("status summary")
    assert [item["uri"] for item in recalled] == [
        "viking://user/tenant-one/memories/events/2026/12/12/own.md",
        "viking://resources/shared/guide.md",
    ]


def test_openviking_sync_enforces_single_shared_deadline_and_partial_recovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Post-settlement sync shares one monotonic deadline across lock, health, create, appends, and commit."""
    clear_managed_turn_memory_cache()
    request_log: list[tuple[str, str, str | None]] = []
    delays: dict[str, float] = {
        "health": 0.55,
        "create": 0.55,
        "user": 0.55,
        "assistant": 0.55,
        "commit": 0.55,
    }
    clock_bump_after: dict[str, float] = {}
    clock_offset = [0.0]
    real_monotonic = time.monotonic
    monkeypatch.setattr(time, "monotonic", lambda: real_monotonic() + clock_offset[0])
    log_lock = threading.Lock()

    class DelayedHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def _json(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            try:
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                return

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            if parsed.path == "/health":
                with log_lock:
                    request_log.append(("GET", "/health", None))
                delay = delays["health"]
                if delay > 0:
                    time.sleep(delay)
                bump = clock_bump_after.pop("health", 0.0)
                if bump > 0:
                    clock_offset[0] += bump
                self._json(200, {"status": "ok", "account_id": "acct-budget", "user_id": "owner"})
                return
            self._json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            parsed = urlparse(self.path)
            if parsed.path == "/api/v1/sessions":
                with log_lock:
                    request_log.append(("POST", "/api/v1/sessions", None))
                delay = delays["create"]
                if delay > 0:
                    time.sleep(delay)
                bump = clock_bump_after.pop("create", 0.0)
                if bump > 0:
                    clock_offset[0] += bump
                self._json(200, {"result": {"session_id": body["session_id"]}})
                return
            if parsed.path.endswith("/messages"):
                role = str(body.get("role") or "")
                with log_lock:
                    request_log.append(("POST", "messages", role))
                delay = delays.get(role, 0.0)
                if delay > 0:
                    time.sleep(delay)
                bump = clock_bump_after.pop(role, 0.0)
                if bump > 0:
                    clock_offset[0] += bump
                self._json(200, {"result": {"ok": True}})
                return
            if parsed.path.endswith("/commit"):
                with log_lock:
                    request_log.append(("POST", "commit", None))
                delay = delays["commit"]
                if delay > 0:
                    time.sleep(delay)
                bump = clock_bump_after.pop("commit", 0.0)
                if bump > 0:
                    clock_offset[0] += bump
                self._json(200, {"result": {"committed": True}})
                return
            self._json(404, {"error": "not found"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), DelayedHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    service_url = f"http://127.0.0.1:{server.server_port}"
    try:
        _write_credentials(tmp_path, service_url=service_url, account_id="acct-budget")
        registry_path = tmp_path / "registry.json"
        registry_path.write_text(json.dumps({"goals": {}}), encoding="utf-8")

        # 0. Default-off / disabled parity makes zero provider calls even when credentials exist.
        _write_machine_config(tmp_path, enabled=False, sync_timeout_seconds=1)
        disabled_plan = {
            "turn_key": "tk-disabled",
            "session": {"native_session_id": "ep-disabled"},
            "work_contract": {"primary_action": "Disabled check"},
        }
        assert (
            configured_post_settlement(
                disabled_plan,
                registry_path=registry_path,
                goal_id="g-budget",
                agent_id="a-budget",
                runtime_root=tmp_path,
                context_strategy_config={"mode": "off"},
                research_mode_config={"enabled": False},
            )
            is None
        )
        assert request_log == []

        # 0b. Transport fails fast with outcome_uncertain=False when timeout budget is <= 0.
        direct_client = OpenVikingManagedTurnClient(service_url=service_url)
        with pytest.raises(OpenVikingTransportError) as exc_info:
            direct_client.create_session("sess-zero", timeout_seconds=0.0)
        assert exc_info.value.outcome_uncertain is False
        assert request_log == []

        # 1. Exact reviewer counterexample: sync_timeout_seconds=1 with 550ms per request
        #    must stay within the 1s budget (not 2.2s+ / 2.8s+) and never return synced.
        _write_machine_config(tmp_path, enabled=True, sync_timeout_seconds=1)
        for idx, compacted in enumerate((False, True), start=1):
            request_log.clear()
            plan = {
                "turn_key": f"tk-550-{idx}",
                "session": {"native_session_id": f"ep-550-{idx}"},
                "work_contract": {"primary_action": "Verify single 1s sync budget"},
            }
            host_result: dict[str, Any] = {
                "turn_key": f"tk-550-{idx}",
                "result_kind": "validated_progress",
                "summary": "Settled output summary",
            }
            if compacted:
                host_result["compaction_observed"] = True
            post = configured_post_settlement(
                plan,
                registry_path=registry_path,
                goal_id="g-budget",
                agent_id="a-budget",
                runtime_root=tmp_path,
                context_strategy_config={"mode": "off"},
                research_mode_config={"enabled": False},
            )
            assert post is not None
            started = real_monotonic()
            dispatch = post(plan, host_result, {})
            elapsed = real_monotonic() - started
            ov_receipt = dispatch["results"]["openviking-managed-turn.settlement"]
            assert elapsed < 1.35, f"sync exceeded 1s budget (compacted={compacted}): {elapsed:.3f}s"
            assert ov_receipt["status"] == "uncertain_pending"
            assert ov_receipt["appended"] == 0
            assert ov_receipt["committed"] is False
            assert ov_receipt["external_writes_performed"] is None
            assert not any(kind == "messages" for _, kind, _ in request_log)
            assert not any(kind == "commit" for _, kind, _ in request_log)

        # 2. Deadline expires cleanly BEFORE assistant append -> preserves confirmed create+user,
        #    stops without sending assistant, and recovers cleanly on next sync with sufficient budget.
        request_log.clear()
        delays.update(
            {"health": 0.01, "create": 0.05, "user": 0.05, "assistant": 0.50, "commit": 0.50}
        )
        clock_bump_after.clear()
        clock_bump_after["user"] = 1.05
        plan_partial = {
            "turn_key": "tk-partial-deadline",
            "session": {"native_session_id": "ep-partial-deadline"},
            "work_contract": {"primary_action": "Confirm user write before deadline"},
        }
        host_partial = {
            "turn_key": "tk-partial-deadline",
            "result_kind": "validated_progress",
            "summary": "Assistant write deferred by deadline",
        }
        post_partial = configured_post_settlement(
            plan_partial,
            registry_path=registry_path,
            goal_id="g-budget",
            agent_id="a-budget",
            runtime_root=tmp_path,
            context_strategy_config={"mode": "off"},
            research_mode_config={"enabled": False},
        )
        assert post_partial is not None
        started = real_monotonic()
        first_dispatch = post_partial(plan_partial, host_partial, {})
        elapsed = real_monotonic() - started
        first_receipt = first_dispatch["results"]["openviking-managed-turn.settlement"]
        assert elapsed < 1.35, f"partial deadline sync took {elapsed:.3f}s"
        assert first_receipt["status"] == "provider_unavailable"
        assert first_receipt["appended"] == 1
        assert first_receipt["committed"] is False
        assert first_receipt["external_writes_performed"] is True
        assert [role for _, kind, role in request_log if kind == "messages"] == ["user"]
        assert sum(1 for _, kind, _ in request_log if kind == "/api/v1/sessions") == 1

        # Subsequent recovery with sufficient budget replays ONLY the unsent assistant step.
        delays.update({"health": 0.0, "create": 0.0, "user": 0.0, "assistant": 0.0, "commit": 0.0})
        recovered = recover_post_settlement(
            plan=plan_partial,
            post_settlement=post_partial,
            journal={
                "status": "committed",
                "host_result": host_partial,
                "post_settlement": first_dispatch,
            },
        )
        retry_receipt = recovered["post_settlement_recovery"]["results"][
            "openviking-managed-turn.settlement"
        ]
        assert retry_receipt["status"] == "synced"
        assert retry_receipt["appended"] == 1
        assert retry_receipt["committed"] is False
        assert sum(1 for _, kind, _ in request_log if kind == "/api/v1/sessions") == 1
        assert [role for _, kind, role in request_log if kind == "messages"] == [
            "user",
            "assistant",
        ]

        # 3. Compaction case: messages confirm right at deadline -> commit skipped before send,
        #    then subsequent sync replays ONLY commit without duplicating messages.
        request_log.clear()
        delays.update({"health": 0.01, "create": 0.0, "user": 0.05, "assistant": 0.05, "commit": 0.50})
        clock_bump_after.clear()
        clock_bump_after["assistant"] = 1.05
        started = real_monotonic()
        compact_timeout = sync_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-budget",
            agent_id="a-budget",
            epoch="ep-partial-deadline",
            turn_key="tk-compact-deadline",
            inbound_summary="Turn right before compaction",
            outbound_summary="Messages finish at deadline",
            compacted=True,
        )
        elapsed = real_monotonic() - started
        assert elapsed < 1.35, f"compaction deadline sync took {elapsed:.3f}s"
        assert compact_timeout["status"] == "provider_unavailable"
        assert compact_timeout["appended"] == 2
        assert compact_timeout["committed"] is False
        assert compact_timeout["external_writes_performed"] is True
        assert not any(kind == "commit" for _, kind, _ in request_log)

        delays.update({"health": 0.0, "create": 0.0, "user": 0.0, "assistant": 0.0, "commit": 0.0})
        compact_recovered = sync_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-budget",
            agent_id="a-budget",
            epoch="ep-partial-deadline",
            turn_key="tk-compact-deadline",
            inbound_summary="Turn right before compaction",
            outbound_summary="Messages finish at deadline",
            compacted=True,
        )
        assert compact_recovered["status"] == "synced"
        assert compact_recovered["appended"] == 0
        assert compact_recovered["committed"] is True
        assert [role for _, kind, role in request_log if kind == "messages"] == [
            "user",
            "assistant",
        ]
        assert sum(1 for _, kind, _ in request_log if kind == "commit") == 1

        # 4. In-flight timeout on assistant append preserves confirmed user write AND uncertainty
        #    for assistant, halts commit, and refuses blind replay on subsequent sync.
        request_log.clear()
        clock_bump_after.clear()
        clock_offset[0] = 0.0
        delays.update(
            {"health": 0.05, "create": 0.15, "user": 0.15, "assistant": 0.90, "commit": 0.0}
        )
        started = real_monotonic()
        inflight = sync_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-budget",
            agent_id="a-budget",
            epoch="ep-inflight-timeout",
            turn_key="tk-inflight-1",
            inbound_summary="User write succeeds",
            outbound_summary="Assistant write times out in-flight",
            compacted=True,
        )
        elapsed = real_monotonic() - started
        assert elapsed < 1.35, f"in-flight timeout sync took {elapsed:.3f}s"
        assert inflight["status"] == "uncertain_pending"
        assert inflight["appended"] == 1
        assert inflight["committed"] is False
        assert inflight["external_writes_performed"] is True
        assert not any(kind == "commit" for _, kind, _ in request_log)

        delays.update({"health": 0.0, "create": 0.0, "user": 0.0, "assistant": 0.0, "commit": 0.0})
        replay_after_timeout = sync_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-budget",
            agent_id="a-budget",
            epoch="ep-inflight-timeout",
            turn_key="tk-inflight-1",
            inbound_summary="User write succeeds",
            outbound_summary="Assistant write times out in-flight",
            compacted=True,
        )
        assert replay_after_timeout["status"] == "uncertain_pending"
        assert replay_after_timeout["appended"] == 0
        assert replay_after_timeout["committed"] is False
        assert replay_after_timeout["external_writes_performed"] is None
        assert [role for _, kind, role in request_log if kind == "messages"] == [
            "user",
            "assistant",
        ]
        assert not any(kind == "commit" for _, kind, _ in request_log)

        # 5. Epoch file-lock wait shares the same sync_timeout_seconds budget (not default 5s).
        request_log.clear()
        delays.update({"health": 0.35, "create": 0.0, "user": 0.0, "assistant": 0.0, "commit": 0.0})
        ns = OpenVikingManagedTurnClient(
            service_url=service_url,
            api_key="ov-secret-key-987654",
            account_id="acct-budget",
            user_id="owner",
        ).resolve_namespace(timeout_seconds=2.0)
        request_log.clear()
        lock_target = _epoch_state_path(
            tmp_path,
            user_space="managed_turn",
            goal_id="g-budget",
            agent_id="a-budget",
            epoch="ep-lock-contention",
            namespace=ns,
        ).with_suffix(".lock")
        lock_target.parent.mkdir(parents=True, exist_ok=True)
        lock_acquired = threading.Event()
        release_lock = threading.Event()

        def _hold_epoch_lock() -> None:
            with exclusive_file_lock(lock_target, operation="test_holder"):
                lock_acquired.set()
                release_lock.wait(timeout=3.0)

        holder = threading.Thread(target=_hold_epoch_lock, daemon=True)
        holder.start()
        assert lock_acquired.wait(timeout=2.0)
        try:
            started = real_monotonic()
            locked_res = sync_managed_turn_memory(
                runtime_root=tmp_path,
                goal_id="g-budget",
                agent_id="a-budget",
                epoch="ep-lock-contention",
                turn_key="tk-lock-1",
                inbound_summary="Blocked on lock",
                outbound_summary="Should time out at 1s total",
            )
            elapsed = real_monotonic() - started
        finally:
            release_lock.set()
            holder.join(timeout=2.0)
        assert elapsed < 1.35, f"lock contention exceeded 1s shared budget: {elapsed:.3f}s"
        assert locked_res["status"] == "provider_unavailable"
        assert locked_res["appended"] == 0
        assert locked_res["committed"] is False
        assert locked_res["external_writes_performed"] is False
        assert not any(kind in {"/api/v1/sessions", "messages", "commit"} for _, kind, _ in request_log)
    finally:
        server.shutdown()
        server.server_close()


def test_openviking_sync_503_slow_error_body_respects_single_deadline(tmp_path: Path) -> None:
    """HTTP 503 with slow headers + slow error body stays within sync_timeout_seconds and stays retryable."""
    clear_managed_turn_memory_cache()
    request_log: list[tuple[str, str]] = []
    mode = ["slow_503"]
    log_lock = threading.Lock()

    class Slow503Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def _json(self, code: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            try:
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                return

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            with log_lock:
                request_log.append(("GET", parsed.path))
            if parsed.path == "/health":
                self._json(200, {"status": "ok", "account_id": "acct-503", "user_id": "owner"})
                return
            self._json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            parsed = urlparse(self.path)
            with log_lock:
                request_log.append(("POST", parsed.path))
            if parsed.path == "/api/v1/sessions":
                if mode[0] == "slow_503":
                    time.sleep(0.70)
                    err_body = json.dumps({"error": "upstream overloaded"}).encode("utf-8")
                    try:
                        self.send_response(503)
                        self.send_header("Content-Type", "application/json")
                        self.send_header("Content-Length", str(len(err_body)))
                        self.end_headers()
                        self.wfile.flush()
                        time.sleep(0.75)
                        self.wfile.write(err_body)
                        self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        return
                    return
                if mode[0] == "fast_503_secret":
                    self._json(503, {"error": "backend failed ov-secret-key-987654"})
                    return
                self._json(200, {"result": {"session_id": body["session_id"]}})
                return
            if parsed.path.endswith("/messages"):
                self._json(200, {"result": {"ok": True}})
                return
            if parsed.path.endswith("/commit"):
                self._json(200, {"result": {"committed": True}})
                return
            self._json(404, {"error": "not found"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Slow503Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    service_url = f"http://127.0.0.1:{server.server_port}"
    try:
        _write_machine_config(tmp_path, enabled=True, sync_timeout_seconds=1)
        _write_credentials(tmp_path, service_url=service_url, account_id="acct-503")
        registry_path = tmp_path / "registry.json"
        registry_path.write_text(json.dumps({"goals": {}}), encoding="utf-8")

        # 1. Direct transport call preserves HTTP 503 status and outcome_uncertain=False within 1s.
        direct_client = OpenVikingManagedTurnClient(
            service_url=service_url,
            api_key="ov-secret-key-987654",
            account_id="acct-503",
            user_id="owner",
        )
        started = time.monotonic()
        with pytest.raises(OpenVikingTransportError) as exc_info:
            direct_client.create_session("sess-slow-503", timeout_seconds=1.0)
        elapsed_direct = time.monotonic() - started
        assert elapsed_direct < 1.25, f"direct 503 exceeded 1s budget: {elapsed_direct:.3f}s"
        assert exc_info.value.status_code == 503
        assert exc_info.value.outcome_uncertain is False

        # 2. Fast 503 still reads and redacts error detail cleanly.
        mode[0] = "fast_503_secret"
        with pytest.raises(OpenVikingTransportError) as fast_exc:
            direct_client.create_session("sess-fast-503", timeout_seconds=1.0)
        assert fast_exc.value.status_code == 503
        assert fast_exc.value.outcome_uncertain is False
        assert "[REDACTED]" in str(fast_exc.value)
        assert "ov-secret-key-987654" not in str(fast_exc.value)

        # 3. Exact reviewer counterexample via real post-settlement hook:
        #    sync_timeout_seconds=1 with 0.70s 503 headers + 0.75s 503 error body
        #    finishes within < 1.25s, returns provider_unavailable, makes zero follow-up requests,
        #    and remains cleanly retryable on recovery.
        mode[0] = "slow_503"
        request_log.clear()
        plan = {
            "turn_key": "tk-slow-503",
            "session": {"native_session_id": "ep-slow-503"},
            "work_contract": {"primary_action": "Verify 503 error body deadline"},
        }
        host_result = {
            "turn_key": "tk-slow-503",
            "result_kind": "validated_progress",
            "summary": "Settled summary for slow 503 test",
        }
        post = configured_post_settlement(
            plan,
            registry_path=registry_path,
            goal_id="g-503",
            agent_id="a-503",
            runtime_root=tmp_path,
            context_strategy_config={"mode": "off"},
            research_mode_config={"enabled": False},
        )
        assert post is not None
        started = time.monotonic()
        first_dispatch = post(plan, host_result, {})
        elapsed_hook = time.monotonic() - started
        ov_receipt = first_dispatch["results"]["openviking-managed-turn.settlement"]
        assert elapsed_hook < 1.25, f"post-settlement 503 exceeded 1s budget: {elapsed_hook:.3f}s"
        assert ov_receipt["status"] == "provider_unavailable"
        assert ov_receipt["appended"] == 0
        assert ov_receipt["committed"] is False
        assert ov_receipt["external_writes_performed"] is False
        assert request_log == [("GET", "/health"), ("POST", "/api/v1/sessions")]

        # Retry succeeds once upstream 503 clears (confirming retryability was preserved).
        mode[0] = "ok"
        recovered = recover_post_settlement(
            plan=plan,
            post_settlement=post,
            journal={
                "status": "committed",
                "host_result": host_result,
                "post_settlement": first_dispatch,
            },
        )
        retry_receipt = recovered["post_settlement_recovery"]["results"][
            "openviking-managed-turn.settlement"
        ]
        assert retry_receipt["status"] == "synced"
        assert retry_receipt["appended"] == 2
        assert retry_receipt["external_writes_performed"] is True
    finally:
        server.shutdown()
        server.server_close()


def test_openviking_user_space_change_isolates_epoch_ledger_and_sessions(tmp_path: Path) -> None:
    """Changing configured user_space isolates epoch ledgers, recall binding, and sync sessions."""
    clear_managed_turn_memory_cache()
    created_sessions: list[str] = []
    appended_messages: list[tuple[str, str]] = []
    search_bodies: list[dict[str, Any]] = []

    class SpaceHandler(BaseHTTPRequestHandler):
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
            if parsed.path == "/health":
                self._json(200, {"status": "ok", "account_id": "acct-space", "user_id": "owner"})
                return
            if parsed.path == "/api/v1/fs/ls":
                self._json(200, {"result": []})
                return
            self._json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            parsed = urlparse(self.path)
            if parsed.path == "/api/v1/sessions":
                created_sessions.append(str(body["session_id"]))
                self._json(200, {"result": {"session_id": body["session_id"]}})
                return
            if parsed.path.endswith("/messages"):
                appended_messages.append((parsed.path, str(body.get("role") or "")))
                self._json(200, {"result": {"ok": True}})
                return
            if parsed.path == "/api/v1/search/search":
                search_bodies.append(body)
                self._json(
                    200,
                    {
                        "result": {
                            "entries": [
                                {
                                    "uri": "viking://user/owner/memories/events/space.md",
                                    "text": "Space-scoped recall entry.",
                                }
                            ]
                        }
                    },
                )
                return
            self._json(404, {"error": "not found"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), SpaceHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    service_url = f"http://127.0.0.1:{server.server_port}"
    try:
        _write_credentials(tmp_path, service_url=service_url, account_id="acct-space")
        _write_machine_config(tmp_path, user_space="space-a")

        # 1. Sync + recall under space-a.
        s_a1 = sync_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-space",
            agent_id="a-space",
            epoch="ep-shared",
            turn_key="tk-1",
            inbound_summary="Turn 1 in space-a",
            outbound_summary="Result 1 in space-a",
        )
        assert s_a1["status"] == "synced"
        space_a_sid = str(s_a1["ov_session_id"])
        assert space_a_sid.startswith("loopx-space-a-")
        assert created_sessions == [space_a_sid]

        r_a = recall_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-space",
            agent_id="a-space",
            epoch="ep-shared",
            query="Recall memory under space-a",
        )
        assert r_a is not None and r_a["status"] == "recalled"
        assert r_a["ov_session_id"] == space_a_sid
        assert search_bodies[-1].get("session_id") == space_a_sid

        # 2. Switch configured user_space to space-b while keeping Goal/agent/epoch/provider identical.
        _write_machine_config(tmp_path, user_space="space-b")

        # Next recall before space-b sync must NOT bind to space-a's session.
        r_b_before = recall_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-space",
            agent_id="a-space",
            epoch="ep-shared",
            query="Recall memory after switching to space-b",
        )
        assert r_b_before is not None and r_b_before["status"] == "recalled"
        assert r_b_before["ov_session_id"] is None
        assert "session_id" not in search_bodies[-1]

        # Next sync creates & writes to a new space-b session (never reusing space-a).
        s_b1 = sync_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-space",
            agent_id="a-space",
            epoch="ep-shared",
            turn_key="tk-1",
            inbound_summary="Turn 1 in space-b",
            outbound_summary="Result 1 in space-b",
        )
        assert s_b1["status"] == "synced"
        assert s_b1["appended"] == 2
        space_b_sid = str(s_b1["ov_session_id"])
        assert space_b_sid != space_a_sid
        assert space_b_sid.startswith("loopx-space-b-")
        assert created_sessions == [space_a_sid, space_b_sid]
        assert appended_messages[-2:] == [
            (f"/api/v1/sessions/{space_b_sid}/messages", "user"),
            (f"/api/v1/sessions/{space_b_sid}/messages", "assistant"),
        ]

        # Recall and subsequent sync under unchanged space-b cleanly reuse space-b's ledger & session.
        r_b_after = recall_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-space",
            agent_id="a-space",
            epoch="ep-shared",
            query="Recall memory under active space-b",
        )
        assert r_b_after is not None and r_b_after["ov_session_id"] == space_b_sid
        assert search_bodies[-1].get("session_id") == space_b_sid

        s_b2 = sync_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-space",
            agent_id="a-space",
            epoch="ep-shared",
            turn_key="tk-2",
            inbound_summary="Turn 2 in space-b",
            outbound_summary="Result 2 in space-b",
        )
        assert s_b2["status"] == "synced"
        assert s_b2["ov_session_id"] == space_b_sid
        assert created_sessions == [space_a_sid, space_b_sid]

        # 3. Persisted ledger metadata verification: mismatched user_space inside ledger is never reused.
        ns = OpenVikingManagedTurnClient(
            service_url=service_url,
            api_key="ov-secret-key-987654",
            account_id="acct-space",
            user_id="owner",
        ).resolve_namespace(timeout_seconds=2.0)
        b_ledger_path = _epoch_state_path(
            tmp_path,
            user_space="space-b",
            goal_id="g-space",
            agent_id="a-space",
            epoch="ep-shared",
            namespace=ns,
        )
        persisted = json.loads(b_ledger_path.read_text(encoding="utf-8"))
        assert persisted["user_space"] == "space-b"
        persisted["user_space"] = "space-a"
        b_ledger_path.write_text(json.dumps(persisted), encoding="utf-8")

        r_b_mismatched = recall_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-space",
            agent_id="a-space",
            epoch="ep-shared",
            query="Recall must reject ledger with mismatched user_space",
        )
        assert r_b_mismatched is not None
        assert r_b_mismatched["ov_session_id"] is None
        assert "session_id" not in search_bodies[-1]

        # 4. Legacy ledger record missing `user_space` must also be rejected (fail-closed).
        del persisted["user_space"]
        b_ledger_path.write_text(json.dumps(persisted), encoding="utf-8")
        r_b_legacy = recall_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-space",
            agent_id="a-space",
            epoch="ep-shared",
            query="Recall must reject legacy ledger lacking user_space",
        )
        assert r_b_legacy is not None
        assert r_b_legacy["ov_session_id"] is None
        assert "session_id" not in search_bodies[-1]

        # 5. Round-trip A -> B -> A cleanly resumes space-a's isolated ledger & session.
        _write_machine_config(tmp_path, user_space="space-a")
        r_a_return = recall_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-space",
            agent_id="a-space",
            epoch="ep-shared",
            query="Recall after switching back to space-a",
        )
        assert r_a_return is not None and r_a_return["status"] == "recalled"
        assert r_a_return["ov_session_id"] == space_a_sid
        assert search_bodies[-1].get("session_id") == space_a_sid

        s_a2 = sync_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-space",
            agent_id="a-space",
            epoch="ep-shared",
            turn_key="tk-2",
            inbound_summary="Turn 2 back in space-a",
            outbound_summary="Result 2 back in space-a",
        )
        assert s_a2["status"] == "synced"
        assert s_a2["ov_session_id"] == space_a_sid
        assert created_sessions == [space_a_sid, space_b_sid]
    finally:
        server.shutdown()
        server.server_close()


def test_openviking_sync_reports_confirmed_writes_when_local_commit_persist_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Local OSError/ENOSPC after provider confirmation still reports truthful external writes and halts replay."""
    clear_managed_turn_memory_cache()
    recorded_messages: list[tuple[str, str]] = []
    recorded_commits: list[str] = []

    class PersistFaultHandler(BaseHTTPRequestHandler):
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
            if urlparse(self.path).path == "/health":
                self._json(200, {"status": "ok", "account_id": "acct-enospc", "user_id": "owner"})
                return
            self._json(404, {"error": "not found"})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            parsed = urlparse(self.path)
            if parsed.path == "/api/v1/sessions":
                self._json(200, {"result": {"session_id": body["session_id"]}})
                return
            if parsed.path.endswith("/messages"):
                recorded_messages.append((str(body.get("role") or ""), str(body.get("content") or "")))
                self._json(200, {"result": {"ok": True}})
                return
            if parsed.path.endswith("/commit"):
                recorded_commits.append(parsed.path)
                self._json(200, {"result": {"committed": True}})
                return
            self._json(404, {"error": "not found"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), PersistFaultHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    service_url = f"http://127.0.0.1:{server.server_port}"
    try:
        _write_machine_config(tmp_path)
        _write_credentials(tmp_path, service_url=service_url, account_id="acct-enospc")

        # Warm the epoch so session_created is False on subsequent turns (isolates append accounting).
        warm = sync_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-enospc",
            agent_id="a-enospc",
            epoch="ep-enospc",
            turn_key="tk-warm",
            inbound_summary="Warm epoch session",
            outbound_summary="Warm epoch complete",
        )
        assert warm["status"] == "synced"
        assert warm["appended"] == 2
        recorded_messages.clear()

        real_write = write_private_json_atomic
        fail_match: dict[str, str | None] = {"turn_key": None, "step": None}

        def _faulty_write(path: Path, payload: Any) -> None:
            tk = fail_match["turn_key"]
            step = fail_match["step"]
            if (
                tk is not None
                and step is not None
                and isinstance(payload, dict)
                and payload.get("turn_ledger", {}).get(tk, {}).get(step) == "committed"
            ):
                raise OSError(errno.ENOSPC, "No space left on device")
            real_write(path, payload)

        monkeypatch.setattr(ov_runtime, "write_private_json_atomic", _faulty_write)

        # Case 1: Provider confirms user append (200 OK), then committed-ledger save raises ENOSPC.
        fail_match.update({"turn_key": "tk-enospc-user", "step": "user"})
        res_user = sync_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-enospc",
            agent_id="a-enospc",
            epoch="ep-enospc",
            turn_key="tk-enospc-user",
            inbound_summary="Confirmed append before disk full",
            outbound_summary="Must not run after disk full",
        )
        assert res_user["status"] == "provider_unavailable"
        assert res_user["appended"] == 1
        assert res_user["committed"] is False
        assert res_user["external_writes_performed"] is True
        assert [role for role, _ in recorded_messages] == ["user"]

        # Prior `uncertain` marker stays intact on disk; re-entering returns uncertain_pending with 0 duplicates.
        fail_match.update({"turn_key": None, "step": None})
        reenter_user = sync_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-enospc",
            agent_id="a-enospc",
            epoch="ep-enospc",
            turn_key="tk-enospc-user",
            inbound_summary="Confirmed append before disk full",
            outbound_summary="Must not run after disk full",
        )
        assert reenter_user["status"] == "uncertain_pending"
        assert reenter_user["appended"] == 0
        assert reenter_user["committed"] is False
        assert reenter_user["external_writes_performed"] is None
        assert [role for role, _ in recorded_messages] == ["user"]

        # Case 2: User persists cleanly, provider confirms assistant append, then ENOSPC hits committed save.
        recorded_messages.clear()
        fail_match.update({"turn_key": "tk-enospc-asst", "step": "assistant"})
        res_asst = sync_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-enospc",
            agent_id="a-enospc",
            epoch="ep-enospc",
            turn_key="tk-enospc-asst",
            inbound_summary="User commits cleanly",
            outbound_summary="Assistant confirms before disk full",
        )
        assert res_asst["status"] == "provider_unavailable"
        assert res_asst["appended"] == 2
        assert res_asst["committed"] is False
        assert res_asst["external_writes_performed"] is True
        assert [role for role, _ in recorded_messages] == ["user", "assistant"]

        fail_match.update({"turn_key": None, "step": None})
        reenter_asst = sync_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-enospc",
            agent_id="a-enospc",
            epoch="ep-enospc",
            turn_key="tk-enospc-asst",
            inbound_summary="User commits cleanly",
            outbound_summary="Assistant confirms before disk full",
        )
        assert reenter_asst["status"] == "uncertain_pending"
        assert reenter_asst["appended"] == 0
        assert reenter_asst["external_writes_performed"] is None
        assert [role for role, _ in recorded_messages] == ["user", "assistant"]

        # Case 3: Compaction commit confirmed by provider, then ENOSPC hits committed save.
        recorded_messages.clear()
        recorded_commits.clear()
        fail_match.update({"turn_key": "tk-enospc-commit", "step": "commit"})
        res_commit = sync_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-enospc",
            agent_id="a-enospc",
            epoch="ep-enospc",
            turn_key="tk-enospc-commit",
            inbound_summary="Turn before compaction",
            outbound_summary="Compaction commit confirms before disk full",
            compacted=True,
        )
        assert res_commit["status"] == "provider_unavailable"
        assert res_commit["appended"] == 2
        assert res_commit["committed"] is True
        assert res_commit["external_writes_performed"] is True
        assert len(recorded_commits) == 1

        fail_match.update({"turn_key": None, "step": None})
        reenter_commit = sync_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-enospc",
            agent_id="a-enospc",
            epoch="ep-enospc",
            turn_key="tk-enospc-commit",
            inbound_summary="Turn before compaction",
            outbound_summary="Compaction commit confirms before disk full",
            compacted=True,
        )
        assert reenter_commit["status"] == "uncertain_pending"
        assert reenter_commit["appended"] == 0
        assert reenter_commit["committed"] is False
        assert reenter_commit["external_writes_performed"] is None
        assert len(recorded_commits) == 1
    finally:
        server.shutdown()
        server.server_close()


def test_extract_turn_query_fallback_without_selected_todo() -> None:
    """Turn query extracts action projections cleanly even when selected_todo is absent."""
    assert (
        _extract_turn_query(
            payload={"work_contract": {"primary_action": "advance_frontier"}},
            decision=None,
        )
        == "advance_frontier"
    )
    assert (
        _extract_turn_query(
            payload={"route": {"effective_action": "replan_goal"}},
            decision=None,
        )
        == "replan_goal"
    )
    assert (
        _extract_turn_query(
            payload={"route": {"effective_action": "replan_goal"}},
            decision={"effective_action": "execute_next"},
        )
        == "execute_next"
    )
    assert (
        _extract_turn_query(
            payload={"work_lane_contract": {"lane": "legacy", "obligation": "ignored"}},
            decision={"recommended_action": "verify_readiness"},
        )
        == "verify_readiness"
    )


def test_recursive_preference_recall_honors_single_deadline_across_depths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Recursive directory listing must recompute remaining deadline before every request."""
    ls_requests: list[tuple[str, float]] = []
    health_timestamps: list[float] = []
    delay_seconds = {"value": 0.55}

    class _SlowPrefHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path == "/health":
                health_timestamps.append(time.monotonic())
                payload = {"status": "ok", "version": "0.5.8"}
            elif parsed.path == "/api/v1/fs/ls":
                qs = parse_qs(parsed.query)
                uri = (qs.get("uri") or [""])[0]
                ls_requests.append((uri, time.monotonic()))
                time.sleep(delay_seconds["value"])
                if uri.endswith("/preferences"):
                    payload = {
                        "status": "ok",
                        "result": [{"uri": f"{uri}/level1", "isDir": True}],
                    }
                elif uri.endswith("/level1"):
                    payload = {
                        "status": "ok",
                        "result": [{"uri": f"{uri}/level2", "isDir": True}],
                    }
                else:
                    payload = {
                        "status": "ok",
                        "result": [{"uri": f"{uri}/style.md", "isDir": False}],
                    }
            elif parsed.path == "/api/v1/content/read":
                payload = {"status": "ok", "result": "Prefer concise, verified answers."}
            else:
                self.send_response(404)
                self.end_headers()
                return
            body = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or "0")
            if length:
                self.rfile.read(length)
            body = json.dumps({"status": "ok", "result": {"memories": []}}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _SlowPrefHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        clear_managed_turn_memory_cache()
        _write_machine_config(
            tmp_path,
            enabled=True,
            auto_recall=True,
            auto_sync=False,
            recall_timeout_seconds=1,
        )
        _write_credentials(tmp_path, service_url=f"http://127.0.0.1:{port}")
        registry_path = tmp_path / "registry.json"
        registry_path.write_text(
            json.dumps({"goals": {}}),
            encoding="utf-8",
        )
        # 1. Positive short-directory control: fast response succeeds and returns preferences cleanly.
        delay_seconds["value"] = 0.01
        fast_payload: dict[str, Any] = {
            "selected_todo": {"todo_id": "todo_fast", "title": "Check fast preference recall"},
        }
        attach_turn_context(
            fast_payload,
            registry_path=registry_path,
            goal_id="g-deadline",
            agent_id="a-deadline",
            decision=fast_payload,
            turn_instance_id="turn_fast_1",
            runtime_root=tmp_path,
            context_strategy_config={"mode": "off"},
            research_mode_config={"enabled": False},
        )
        recalled = fast_payload.get("openviking_memory") or {}
        assert recalled.get("status") == "recalled", fast_payload
        assert "Prefer concise, verified answers." in str(recalled.get("advisory_recall") or ""), fast_payload
        assert any(uri.endswith("/level2") for uri, _ in ls_requests)

        # 2. Slow recursive directory control: root (0.55s) + level1 (0.55s) exhausts the 1.0s budget;
        # level2 must never be requested and all fs/ls requests stay within the single shared deadline.
        clear_managed_turn_memory_cache()
        ls_requests.clear()
        health_timestamps.clear()
        delay_seconds["value"] = 0.55
        slow_payload: dict[str, Any] = {
            "selected_todo": {"todo_id": "todo_slow", "title": "Check slow preference deadline"},
        }
        attach_turn_context(
            slow_payload,
            registry_path=registry_path,
            goal_id="g-deadline",
            agent_id="a-deadline",
            decision=slow_payload,
            turn_instance_id="turn_slow_1",
            runtime_root=tmp_path,
            context_strategy_config={"mode": "off"},
            research_mode_config={"enabled": False},
        )
        finished = time.monotonic()
        assert (slow_payload.get("openviking_memory") or {}).get("status") != "recalled", slow_payload
        assert health_timestamps, "expected OpenViking /health probe"
        health_at = health_timestamps[0]
        ov_elapsed = finished - health_at
        requested_uris = [uri for uri, _ in ls_requests]
        assert len(requested_uris) >= 1, requested_uris
        assert not any(uri.endswith("/level2") for uri in requested_uris), requested_uris
        assert len(requested_uris) <= 2, requested_uris
        assert all((ts - health_at) < 1.0 for _, ts in ls_requests), ls_requests
        assert ov_elapsed < 1.25, f"OpenViking recall exceeded 1.0s deadline: {ov_elapsed:.3f}s"
    finally:
        server.shutdown()
        server.server_close()


def test_uncertain_write_survives_200_subsequent_turns_without_reposting(
    tmp_path: Path,
) -> None:
    """Ledger pruning must evict only confirmed entries so uncertain writes never re-POST after 200 turns."""
    posted_keys: list[str] = []
    drop_once = {"key": "tk-uncertain-0"}

    class _LedgerHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            body = json.dumps({"status": "ok", "version": "0.5.8"}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(length) if length else b"{}"
            if "/messages" in self.path:
                idem = str(self.headers.get("X-Idempotency-Key") or "")
                posted_keys.append(idem)
                if drop_once["key"] and drop_once["key"] in raw.decode("utf-8", errors="ignore"):
                    drop_once["key"] = ""
                    # Simulate server-side disconnect right after reading body -> uncertain outcome.
                    self.close_connection = True
                    return
            body = json.dumps({"status": "ok", "result": {"ok": True}}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _LedgerHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        clear_managed_turn_memory_cache()
        _write_machine_config(
            tmp_path,
            enabled=True,
            auto_recall=False,
            auto_sync=True,
            sync_timeout_seconds=3,
        )
        _write_credentials(tmp_path, service_url=f"http://127.0.0.1:{port}")
        first = sync_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-prune",
            agent_id="a-prune",
            epoch="ep-prune",
            turn_key="tk-uncertain-0",
            inbound_summary="Marker tk-uncertain-0 initial request",
            outbound_summary="Marker tk-uncertain-0 reply",
        )
        assert first["status"] == "uncertain_pending"
        uncertain_posts_after_first = len(posted_keys)
        assert uncertain_posts_after_first == 1
        assert posted_keys[0]

        # Immediate replay -> still uncertain_pending, no duplicate POST.
        replay0 = sync_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-prune",
            agent_id="a-prune",
            epoch="ep-prune",
            turn_key="tk-uncertain-0",
            inbound_summary="Marker tk-uncertain-0 initial request",
            outbound_summary="Marker tk-uncertain-0 reply",
        )
        assert replay0["status"] == "uncertain_pending"
        assert len(posted_keys) == uncertain_posts_after_first

        # Run 199 subsequent successful turns, verify replay still uncertain_pending.
        for idx in range(1, 200):
            ok_res = sync_managed_turn_memory(
                runtime_root=tmp_path,
                goal_id="g-prune",
                agent_id="a-prune",
                epoch="ep-prune",
                turn_key=f"tk-ok-{idx}",
                inbound_summary=f"Turn {idx} prompt",
                outbound_summary="",
            )
            assert ok_res["status"] == "synced"
        posts_at_199 = len(posted_keys)
        replay199 = sync_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-prune",
            agent_id="a-prune",
            epoch="ep-prune",
            turn_key="tk-uncertain-0",
            inbound_summary="Marker tk-uncertain-0 initial request",
            outbound_summary="Marker tk-uncertain-0 reply",
        )
        assert replay199["status"] == "uncertain_pending"
        assert len(posted_keys) == posts_at_199

        # 200th (and 201st) subsequent successful turn triggers ledger pruning -> uncertain must survive!
        for idx in (200, 201):
            ok_res = sync_managed_turn_memory(
                runtime_root=tmp_path,
                goal_id="g-prune",
                agent_id="a-prune",
                epoch="ep-prune",
                turn_key=f"tk-ok-{idx}",
                inbound_summary=f"Turn {idx} prompt",
                outbound_summary="",
            )
            assert ok_res["status"] == "synced"
        posts_at_201 = len(posted_keys)
        replay201 = sync_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-prune",
            agent_id="a-prune",
            epoch="ep-prune",
            turn_key="tk-uncertain-0",
            inbound_summary="Marker tk-uncertain-0 initial request",
            outbound_summary="Marker tk-uncertain-0 reply",
        )
        assert replay201["status"] == "uncertain_pending"
        assert replay201["appended"] == 0
        assert len(posted_keys) == posts_at_201
        assert posted_keys.count(posted_keys[0]) == 1
    finally:
        server.shutdown()
        server.server_close()


def test_unreadable_and_malformed_epoch_ledger_preserves_file_and_skips_repost(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unreadable or malformed ledgers must stay untouched and never resend uncertain messages."""
    posted_keys: list[str] = []
    drop_once = {"key": "tk-corrupt-0"}

    class _LedgerGuardHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            body = json.dumps({"status": "ok", "version": "0.5.8"}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(length) if length else b"{}"
            if "/messages" in self.path:
                idem = str(self.headers.get("X-Idempotency-Key") or "")
                posted_keys.append(idem)
                if drop_once["key"] and drop_once["key"] in raw.decode("utf-8", errors="ignore"):
                    drop_once["key"] = ""
                    self.close_connection = True
                    return
            body = json.dumps({"status": "ok", "result": {"ok": True}}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _LedgerGuardHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        clear_managed_turn_memory_cache()
        _write_machine_config(
            tmp_path,
            enabled=True,
            auto_recall=False,
            auto_sync=True,
            sync_timeout_seconds=3,
        )
        _write_credentials(tmp_path, service_url=f"http://127.0.0.1:{port}")
        first = sync_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-corrupt",
            agent_id="a-corrupt",
            epoch="ep-corrupt",
            turn_key="tk-corrupt-0",
            inbound_summary="Marker tk-corrupt-0 initial request",
            outbound_summary="Marker tk-corrupt-0 reply",
        )
        assert first["status"] == "uncertain_pending"
        assert len(posted_keys) == 1
        assert posted_keys[0]

        state_files = list(tmp_path.rglob("epoch-*.json"))
        assert len(state_files) == 1
        state_file = state_files[0]
        original_bytes = state_file.read_bytes()

        # 1. Transient PermissionError while reading the ledger -> no POST, file untouched.
        real_read_text = Path.read_text

        def _fail_ledger_read(self_path: Path, *args: object, **kwargs: object) -> str:
            if self_path == state_file:
                raise PermissionError("simulated transient read denial")
            return real_read_text(self_path, *args, **kwargs)

        monkeypatch.setattr(Path, "read_text", _fail_ledger_read)
        denied = sync_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-corrupt",
            agent_id="a-corrupt",
            epoch="ep-corrupt",
            turn_key="tk-corrupt-0",
            inbound_summary="Marker tk-corrupt-0 initial request",
            outbound_summary="Marker tk-corrupt-0 reply",
        )
        assert denied["status"] == "ledger_unreadable"
        assert denied["external_writes_performed"] is False
        assert len(posted_keys) == 1
        assert state_file.read_bytes() == original_bytes

        # Recovery replay -> still uncertain_pending, zero new POSTs!
        monkeypatch.setattr(Path, "read_text", real_read_text)
        recovered = sync_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-corrupt",
            agent_id="a-corrupt",
            epoch="ep-corrupt",
            turn_key="tk-corrupt-0",
            inbound_summary="Marker tk-corrupt-0 initial request",
            outbound_summary="Marker tk-corrupt-0 reply",
        )
        assert recovered["status"] == "uncertain_pending"
        assert len(posted_keys) == 1

        # 2. Truncated JSON, unknown schema, and list turn_ledger -> all preserve bytes & skip POST.
        valid_doc = json.loads(original_bytes.decode("utf-8"))
        bad_step_ledger = {
            k: {**v, "user": "corrupt_unknown_status"} if isinstance(v, dict) else v
            for k, v in (valid_doc.get("turn_ledger") or {}).items()
        }
        malformed_payloads = [
            b'{"schema_version": "openviking_managed_turn_epoch_v0"',
            json.dumps({**valid_doc, "schema_version": "unknown_schema_v99"}).encode("utf-8"),
            json.dumps({**valid_doc, "turn_ledger": ["not-a-dict"]}).encode("utf-8"),
            json.dumps({**valid_doc, "turn_ledger": None}).encode("utf-8"),
            json.dumps({**valid_doc, "turn_ledger": bad_step_ledger}).encode("utf-8"),
        ]
        for bad_bytes in malformed_payloads:
            state_file.write_bytes(bad_bytes)
            bad_res = sync_managed_turn_memory(
                runtime_root=tmp_path,
                goal_id="g-corrupt",
                agent_id="a-corrupt",
                epoch="ep-corrupt",
                turn_key="tk-corrupt-0",
                inbound_summary="Marker tk-corrupt-0 initial request",
                outbound_summary="Marker tk-corrupt-0 reply",
            )
            assert bad_res["status"] == "ledger_unreadable"
            assert bad_res["external_writes_performed"] is False
            assert len(posted_keys) == 1
            assert state_file.read_bytes() == bad_bytes
    finally:
        server.shutdown()
        server.server_close()


def test_goal_shared_sync_shares_single_outer_deadline(tmp_path: Path) -> None:
    """Goal-shared sync must inherit the outer sync_timeout_seconds deadline without extending it."""
    import time as _time

    message_posts: list[str] = []
    commit_posts: list[str] = []

    class _SlowSyncHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            user = str(self.headers.get("X-OpenViking-User") or "default")
            body = json.dumps({"status": "ok", "version": "0.5.8", "user_id": user}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or "0")
            _ = self.rfile.read(length) if length else b"{}"
            user = str(self.headers.get("X-OpenViking-User") or "default")
            if "/messages" in self.path:
                message_posts.append(user)
                _time.sleep(0.85)
            elif "/commit" in self.path:
                commit_posts.append(user)
            body = json.dumps({"status": "ok", "result": {"ok": True}}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _SlowSyncHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        clear_managed_turn_memory_cache()
        _write_machine_config(
            tmp_path,
            enabled=True,
            auto_recall=False,
            auto_sync=True,
            goal_shared_memory=True,
            sync_timeout_seconds=3,
        )
        _write_credentials(tmp_path, service_url=f"http://127.0.0.1:{port}")
        t0 = _time.monotonic()
        res = sync_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-deadline",
            agent_id="agent-a",
            epoch="ep-deadline",
            turn_key="tk-deadline-1",
            inbound_summary="Standing rule: always use plain language in updates",
            outbound_summary="Acknowledged plain language update rule.",
            commit_immediately=True,
            share_to_goal_scope=True,
        )
        elapsed = _time.monotonic() - t0
        assert res["status"] == "synced"
        assert res["committed"] is True
        assert res["goal_shared_synced"] is False
        assert elapsed < 3.4, f"shared sync exceeded single 3s budget: {elapsed:.2f}s"
        assert message_posts.count("owner") == 2
        assert commit_posts == ["owner"]
    finally:
        server.shutdown()
        server.server_close()


def test_recall_hydrates_uri_only_entries_for_personal_and_goal_shared(
    tmp_path: Path,
) -> None:
    """When OpenViking returns detail='uri' with empty text, recall hydrates file content."""
    search_bodies: list[dict[str, Any]] = []

    class _UriOnlyHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            user = str(self.headers.get("X-OpenViking-User") or "default")
            if self.path.startswith("/health"):
                payload: dict[str, Any] = {"status": "ok", "version": "0.5.8", "user_id": user}
            elif self.path.startswith("/api/v1/fs/ls"):
                self.send_response(404)
                self.end_headers()
                return
            elif self.path.startswith("/api/v1/content/read"):
                if "shared-rule.md" in self.path:
                    payload = {"status": "ok", "result": "Shared rule: explain sources plainly."}
                else:
                    payload = {"status": "ok", "result": "Personal note: keep summaries concise."}
            else:
                payload = {"status": "ok", "result": []}
            body = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or "0")
            raw = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            user = str(self.headers.get("X-OpenViking-User") or "default")
            if self.path == "/api/v1/search/search":
                search_bodies.append(raw)
                if user == "goal-g-uri":
                    entries = [
                        {
                            "uri": "viking://user/goal-g-uri/memories/events/2026/12/14/shared-rule.md",
                            "score": 0.78,
                            "detail": "uri",
                            "text": "",
                        }
                    ]
                else:
                    entries = [
                        {
                            "uri": f"viking://user/{user}/memories/events/2026/12/14/personal.md",
                            "score": 0.72,
                            "detail": "uri",
                            "text": "",
                        }
                    ]
                payload = {"status": "ok", "result": {"entries": entries}}
            else:
                payload = {"status": "ok", "result": {}}
            body = json.dumps(payload).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _UriOnlyHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        clear_managed_turn_memory_cache()
        _write_machine_config(
            tmp_path,
            enabled=True,
            auto_recall=True,
            auto_sync=False,
            goal_shared_memory=True,
            recall_timeout_seconds=4,
        )
        _write_credentials(tmp_path, service_url=f"http://127.0.0.1:{port}")
        res = recall_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-uri",
            agent_id="agent-uri",
            epoch="ep-uri",
            query="plain source explanation rule",
        )
        assert res is not None
        assert res["status"] == "recalled"
        assert res["entry_count"] == 1
        assert res["shared_goal_count"] == 1
        assert "Shared rule: explain sources plainly." in res["prompt_block"]
        assert "Personal note: keep summaries concise." in res["prompt_block"]
        assert search_bodies and all(b.get("query_expansion") == "off" for b in search_bodies)
    finally:
        server.shutdown()
        server.server_close()


def test_goal_shared_retry_merges_external_writes_performed_across_three_calls(
    tmp_path: Path,
) -> None:
    """When personal sync is deduped and shared retry succeeds, external_writes_performed must be True."""
    from loopx.capabilities.turn_memory import capture_quota_refresh_memory

    fail_shared_once = {"remaining": 1}
    post_counts: dict[str, int] = {}

    class _RetrySharedHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            user = str(self.headers.get("X-OpenViking-User") or "default")
            body = json.dumps({"status": "ok", "version": "0.5.8", "user_id": user}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or "0")
            _ = self.rfile.read(length) if length else b"{}"
            user = str(self.headers.get("X-OpenViking-User") or "default")
            if "/messages" in self.path and user == "goal-g-shared-retry" and fail_shared_once["remaining"] > 0:
                fail_shared_once["remaining"] -= 1
                self.send_response(503)
                self.end_headers()
                return
            post_counts[user] = post_counts.get(user, 0) + 1
            body = json.dumps({"status": "ok", "result": {"ok": True}}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _RetrySharedHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        clear_managed_turn_memory_cache()
        _write_machine_config(
            tmp_path,
            enabled=True,
            auto_recall=False,
            auto_sync=True,
            goal_shared_memory=True,
            sync_timeout_seconds=4,
        )
        _write_credentials(tmp_path, service_url=f"http://127.0.0.1:{port}")
        common = dict(
            runtime_root=tmp_path,
            goal_id="g-shared-retry",
            agent_id="worker-retry",
            turn_instance_id="eff-retry-1",
            recommended_action="From now on always use plain language and cite concrete sources.",
            payload={
                "summary": "From now on always use plain language and cite concrete sources.",
                "next_action": "Apply plain-language rule across future updates.",
                "effect_id": "eff-retry-1",
            },
        )
        first = capture_quota_refresh_memory(**common)
        assert first is not None
        assert first["status"] == "synced"
        assert first["goal_shared_synced"] is False
        assert first["external_writes_performed"] is True

        second = capture_quota_refresh_memory(**common)
        assert second is not None
        assert second["status"] == "synced"
        assert second["goal_shared_synced"] is True
        assert second["external_writes_performed"] is True

        third = capture_quota_refresh_memory(**common)
        assert third is not None
        assert third["status"] == "deduped"
        assert third["goal_shared_synced"] is True
        assert third["external_writes_performed"] is False
    finally:
        server.shutdown()
        server.server_close()


def test_incomplete_failed_retryable_turn_retained_across_200_later_turns(
    tmp_path: Path,
) -> None:
    """Partial turn (user committed, assistant failed_retryable) must not be pruned after 200 later turns."""
    fail_target_assistant = {"remaining": 1}
    recorded_messages: list[tuple[str, str]] = []

    class _PartialRetryHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def do_GET(self) -> None:
            body = json.dumps({"status": "ok", "version": "0.5.8", "user_id": "owner"}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(length) if length else b"{}"
            payload = json.loads(raw.decode("utf-8")) if raw else {}
            idem = str(self.headers.get("X-Idempotency-Key") or "")
            if "/messages" in self.path:
                role = str(payload.get("role") or "")
                content = str(payload.get("content") or "")
                if role == "assistant" and "TARGET_OUTBOUND" in content and fail_target_assistant["remaining"] > 0:
                    fail_target_assistant["remaining"] -= 1
                    self.send_response(503)
                    self.end_headers()
                    return
                if "TARGET_INBOUND" in content or "TARGET_OUTBOUND" in content:
                    recorded_messages.append((role, idem))
            body = json.dumps({"status": "ok", "result": {"ok": True}}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _PartialRetryHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        clear_managed_turn_memory_cache()
        _write_machine_config(
            tmp_path,
            enabled=True,
            auto_recall=False,
            auto_sync=True,
            commit_on_compaction=False,
            goal_shared_memory=False,
            sync_timeout_seconds=10,
        )
        _write_credentials(tmp_path, service_url=f"http://127.0.0.1:{port}")
        first = sync_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-prune",
            agent_id="a-prune",
            epoch="ep-prune",
            turn_key="tk-partial-0",
            inbound_summary="TARGET_INBOUND",
            outbound_summary="TARGET_OUTBOUND",
        )
        assert first["status"] == "provider_unavailable"
        assert first["appended"] == 1
        assert len(recorded_messages) == 1 and recorded_messages[0][0] == "user"

        # Complete 205 subsequent turns in the same epoch to exceed _TURN_MEMORY_HISTORY_LIMIT (200).
        for idx in range(205):
            res = sync_managed_turn_memory(
                runtime_root=tmp_path,
                goal_id="g-prune",
                agent_id="a-prune",
                epoch="ep-prune",
                turn_key=f"tk-later-{idx}",
                inbound_summary=f"later inbound {idx}",
                outbound_summary=f"later outbound {idx}",
            )
            assert res["status"] == "synced"

        # Retry the original partial turn: only assistant may be sent; user must not be resent.
        recovered = sync_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-prune",
            agent_id="a-prune",
            epoch="ep-prune",
            turn_key="tk-partial-0",
            inbound_summary="TARGET_INBOUND",
            outbound_summary="TARGET_OUTBOUND",
        )
        assert recovered["status"] == "synced"
        assert recovered["appended"] == 1
        assert [role for role, _ in recorded_messages] == ["user", "assistant"]
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("failure_mode", ["commit_503", "deadline_before_commit"])
def test_openviking_pending_commit_entry_not_pruned_across_200_turns_never_replays_messages(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure_mode: str,
) -> None:
    """A compacted turn awaiting session commit must stay in turn_ledger across 200+ turns so recovery never resends messages."""
    import time as time_mod
    from loopx.extensions.openviking_managed_turn import runtime as ov_runtime

    target_idempotency_keys: list[str] = []
    commit_attempts = 0
    fail_assistant_once = failure_mode == "commit_503"
    fail_commit_once = False

    class _PendingCommitHandler(BaseHTTPRequestHandler):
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
            self._send(200, {"status": "ok", "version": "0.5.8", "user_id": "owner"})

        def do_POST(self) -> None:  # noqa: N802
            nonlocal fail_assistant_once, fail_commit_once, commit_attempts
            length = int(self.headers.get("Content-Length") or "0")
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
            idem = self.headers.get("X-Idempotency-Key") or ""
            if self.path.endswith("/sessions"):
                self._send(200, {"status": "ok", "result": {"session_id": "ov-sess-pendcommit"}})
                return
            if self.path.endswith("/messages"):
                content = str(body.get("content") or "")
                role = str(body.get("role") or "")
                if "TARGET_COMPACT_" in content:
                    if role == "assistant" and fail_assistant_once:
                        fail_assistant_once = False
                        self._send(503, {"status": "error", "error": "assistant transient 503"})
                        return
                    target_idempotency_keys.append(idem)
                self._send(200, {"status": "ok"})
                return
            if self.path.endswith("/commit"):
                commit_attempts += 1
                if fail_commit_once:
                    fail_commit_once = False
                    self._send(503, {"status": "error", "error": "commit transient 503"})
                    return
                self._send(200, {"status": "ok", "result": {"committed": True}})
                return
            self._send(404, {"status": "error"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), _PendingCommitHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        clear_managed_turn_memory_cache()
        _write_machine_config(
            tmp_path,
            enabled=True,
            auto_recall=False,
            auto_sync=True,
            commit_on_compaction=True,
            goal_shared_memory=False,
            sync_timeout_seconds=1 if failure_mode == "deadline_before_commit" else 10,
        )
        _write_credentials(tmp_path, service_url=f"http://127.0.0.1:{port}")

        if failure_mode == "commit_503":
            first = sync_managed_turn_memory(
                runtime_root=tmp_path,
                goal_id="g-pcommit",
                agent_id="a-pcommit",
                epoch="ep-pcommit",
                turn_key="tk-compact-0",
                inbound_summary="TARGET_COMPACT_IN",
                outbound_summary="TARGET_COMPACT_OUT",
                compacted=True,
            )
            assert first["status"] == "provider_unavailable"
            assert first["appended"] == 1

            for idx in range(200):
                res = sync_managed_turn_memory(
                    runtime_root=tmp_path,
                    goal_id="g-pcommit",
                    agent_id="a-pcommit",
                    epoch="ep-pcommit",
                    turn_key=f"tk-fill-a-{idx}",
                    inbound_summary=f"fill a {idx}",
                    outbound_summary=f"fill out a {idx}",
                    compacted=False,
                )
                assert res["status"] == "synced"

            fail_commit_once = True
            second = sync_managed_turn_memory(
                runtime_root=tmp_path,
                goal_id="g-pcommit",
                agent_id="a-pcommit",
                epoch="ep-pcommit",
                turn_key="tk-compact-0",
                inbound_summary="TARGET_COMPACT_IN",
                outbound_summary="TARGET_COMPACT_OUT",
                compacted=True,
            )
            assert second["status"] == "provider_unavailable"
            assert second["appended"] == 1
            assert second["committed"] is False

            for idx in range(200):
                res = sync_managed_turn_memory(
                    runtime_root=tmp_path,
                    goal_id="g-pcommit",
                    agent_id="a-pcommit",
                    epoch="ep-pcommit",
                    turn_key=f"tk-fill-b-{idx}",
                    inbound_summary=f"fill b {idx}",
                    outbound_summary=f"fill out b {idx}",
                    compacted=False,
                )
                assert res["status"] == "synced"
        else:
            real_persist = ov_runtime._persist_epoch_state
            slept = {"done": False}

            def _slow_after_synced_keys(path: Path, state_obj: dict[str, Any]) -> None:
                real_persist(path, state_obj)
                if not slept["done"] and "tk-compact-0" in (state_obj.get("synced_turn_keys") or []):
                    slept["done"] = True
                    time_mod.sleep(1.05)

            monkeypatch.setattr(ov_runtime, "_persist_epoch_state", _slow_after_synced_keys)
            first = sync_managed_turn_memory(
                runtime_root=tmp_path,
                goal_id="g-pcommit",
                agent_id="a-pcommit",
                epoch="ep-pcommit",
                turn_key="tk-compact-0",
                inbound_summary="TARGET_COMPACT_IN",
                outbound_summary="TARGET_COMPACT_OUT",
                compacted=True,
            )
            monkeypatch.setattr(ov_runtime, "_persist_epoch_state", real_persist)
            assert first["status"] == "provider_unavailable"
            assert first["appended"] == 2
            assert first["committed"] is False

            for idx in range(200):
                res = sync_managed_turn_memory(
                    runtime_root=tmp_path,
                    goal_id="g-pcommit",
                    agent_id="a-pcommit",
                    epoch="ep-pcommit",
                    turn_key=f"tk-fill-d-{idx}",
                    inbound_summary=f"fill d {idx}",
                    outbound_summary=f"fill out d {idx}",
                    compacted=False,
                )
                assert res["status"] == "synced"

        final_recovery = sync_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-pcommit",
            agent_id="a-pcommit",
            epoch="ep-pcommit",
            turn_key="tk-compact-0",
            inbound_summary="TARGET_COMPACT_IN",
            outbound_summary="TARGET_COMPACT_OUT",
            compacted=True,
        )
        assert final_recovery["status"] == "synced"
        assert final_recovery["appended"] == 0
        assert final_recovery["committed"] is True
        assert len(target_idempotency_keys) == 2
        assert len(set(target_idempotency_keys)) == 2

        # Immediate replay of the exact same immutable journal must NOT re-issue /commit!
        commits_before_replay = commit_attempts
        replayed = sync_managed_turn_memory(
            runtime_root=tmp_path,
            goal_id="g-pcommit",
            agent_id="a-pcommit",
            epoch="ep-pcommit",
            turn_key="tk-compact-0",
            inbound_summary="TARGET_COMPACT_IN",
            outbound_summary="TARGET_COMPACT_OUT",
            compacted=True,
        )
        assert replayed["status"] in {"deduped", "synced"}
        assert replayed["appended"] == 0
        assert replayed["committed"] is False
        assert replayed["external_writes_performed"] is False
        assert commit_attempts == commits_before_replay
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("commit_on_compaction", [False, True])
@pytest.mark.parametrize("compaction_observed", [False, True])
def test_managed_settlement_callback_respects_commit_on_compaction_setting(
    tmp_path: Path,
    commit_on_compaction: bool,
    compaction_observed: bool,
) -> None:
    """Ordinary managed turn compaction must respect commit_on_compaction=False via configured_post_settlement."""
    from loopx.capabilities.turn_memory.hooks import turn_memory_settlement_registration

    message_posts = 0
    commit_bodies: list[dict[str, Any]] = []

    class _CompactToggleHandler(BaseHTTPRequestHandler):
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
            self._send(200, {"status": "ok", "version": "0.5.8", "user_id": "owner"})

        def do_POST(self) -> None:  # noqa: N802
            nonlocal message_posts
            length = int(self.headers.get("Content-Length") or "0")
            raw_body = self.rfile.read(length) if length else b"{}"
            if self.path.endswith("/sessions"):
                self._send(200, {"status": "ok", "result": {"session_id": "ov-sess-ctoggle"}})
                return
            if self.path.endswith("/messages"):
                message_posts += 1
                self._send(200, {"status": "ok"})
                return
            if self.path.endswith("/commit"):
                commit_bodies.append(json.loads(raw_body.decode("utf-8") or "{}"))
                self._send(200, {"status": "ok", "result": {"committed": True}})
                return
            self._send(404, {"status": "error"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), _CompactToggleHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        clear_managed_turn_memory_cache()
        _write_machine_config(
            tmp_path,
            enabled=True,
            auto_recall=False,
            auto_sync=True,
            commit_on_compaction=commit_on_compaction,
            goal_shared_memory=False,
            sync_timeout_seconds=10,
        )
        _write_credentials(tmp_path, service_url=f"http://127.0.0.1:{port}")
        plan = {
            "goal_id": "g-ctoggle",
            "agent_id": "a-ctoggle",
            "turn_key": "tk-ctoggle-1",
            "transaction": {"turn_key": "tk-ctoggle-1"},
            "selected_todo": {"title": "Run routine unit verification"},
        }
        hook = turn_memory_settlement_registration(
            plan,
            runtime_root=tmp_path,
            goal_id="g-ctoggle",
            agent_id="a-ctoggle",
        )
        assert hook is not None
        out = hook.callback(
            plan,
            {
                "result_kind": "validated_progress",
                "summary": "Routine unit verification passed cleanly.",
                "compaction_observed": compaction_observed,
                "turn_key": "tk-ctoggle-1",
            },
            {},
        )
        assert out["status"] == "synced"
        assert message_posts == 2
        expected_commit = commit_on_compaction and compaction_observed
        assert out["committed"] is expected_commit
        assert len(commit_bodies) == (1 if expected_commit else 0)
        if expected_commit:
            assert commit_bodies[0].get("keep_recent_count") == 0
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("commit_on_compaction", [False, True])
@pytest.mark.parametrize("compaction_observed", [False, True])
def test_managed_settlement_feedback_and_compaction_keep_recent_count(
    tmp_path: Path,
    commit_on_compaction: bool,
    compaction_observed: bool,
) -> None:
    """Feedback triggers a non-final commit (keep_recent_count=2) even on compaction when commit_on_compaction=False."""
    from loopx.capabilities.turn_memory.hooks import turn_memory_settlement_registration

    message_posts = 0
    commit_bodies: list[dict[str, Any]] = []

    class _FeedbackCompactHandler(BaseHTTPRequestHandler):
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
            self._send(200, {"status": "ok", "version": "0.5.8", "user_id": "owner"})

        def do_POST(self) -> None:  # noqa: N802
            nonlocal message_posts
            length = int(self.headers.get("Content-Length") or "0")
            raw_body = self.rfile.read(length) if length else b"{}"
            if self.path.endswith("/sessions"):
                self._send(200, {"status": "ok", "result": {"session_id": "ov-sess-fbcompact"}})
                return
            if self.path.endswith("/messages"):
                message_posts += 1
                self._send(200, {"status": "ok"})
                return
            if self.path.endswith("/commit"):
                commit_bodies.append(json.loads(raw_body.decode("utf-8") or "{}"))
                self._send(200, {"status": "ok", "result": {"committed": True}})
                return
            self._send(404, {"status": "error"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), _FeedbackCompactHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        clear_managed_turn_memory_cache()
        _write_machine_config(
            tmp_path,
            enabled=True,
            auto_recall=False,
            auto_sync=True,
            commit_on_compaction=commit_on_compaction,
            goal_shared_memory=False,
            sync_timeout_seconds=10,
        )
        _write_credentials(tmp_path, service_url=f"http://127.0.0.1:{port}")
        plan = {
            "goal_id": "g-fbcompact",
            "agent_id": "a-fbcompact",
            "turn_key": "tk-fbcompact-1",
            "transaction": {"turn_key": "tk-fbcompact-1"},
            "selected_todo": {"title": "Please always include a summary"},
        }
        hook = turn_memory_settlement_registration(
            plan,
            runtime_root=tmp_path,
            goal_id="g-fbcompact",
            agent_id="a-fbcompact",
        )
        assert hook is not None
        out = hook.callback(
            plan,
            {
                "result_kind": "validated_progress",
                "primary_action": "Please always include a summary",
                "summary": "Included concise summary per explicit preference.",
                "compaction_observed": compaction_observed,
                "turn_key": "tk-fbcompact-1",
            },
            {},
        )
        assert out["status"] == "synced"
        assert out["committed"] is True
        assert message_posts == 2
        assert len(commit_bodies) == 1
        expected_keep = 0 if (commit_on_compaction and compaction_observed) else 2
        assert commit_bodies[0].get("keep_recent_count") == expected_keep
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("commit_on_compaction", [False, True])
@pytest.mark.parametrize("third_turn_compacted", [False, True])
def test_managed_settlement_periodic_commits_stay_active_when_commit_on_compaction_disabled(
    tmp_path: Path,
    commit_on_compaction: bool,
    third_turn_compacted: bool,
) -> None:
    """Seven ordinary turns perform periodic commits at turns 3 & 6 regardless of commit_on_compaction."""
    from loopx.capabilities.turn_memory.hooks import turn_memory_settlement_registration

    message_posts = 0
    commit_bodies: list[dict[str, Any]] = []

    class _PeriodicHandler(BaseHTTPRequestHandler):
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
            self._send(200, {"status": "ok", "version": "0.5.8", "user_id": "owner"})

        def do_POST(self) -> None:  # noqa: N802
            nonlocal message_posts
            length = int(self.headers.get("Content-Length") or "0")
            raw_body = self.rfile.read(length) if length else b"{}"
            if self.path.endswith("/sessions"):
                self._send(200, {"status": "ok", "result": {"session_id": "ov-sess-periodic"}})
                return
            if self.path.endswith("/messages"):
                message_posts += 1
                self._send(200, {"status": "ok"})
                return
            if self.path.endswith("/commit"):
                commit_bodies.append(json.loads(raw_body.decode("utf-8") or "{}"))
                self._send(200, {"status": "ok", "result": {"committed": True}})
                return
            self._send(404, {"status": "error"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), _PeriodicHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        clear_managed_turn_memory_cache()
        _write_machine_config(
            tmp_path,
            enabled=True,
            auto_recall=False,
            auto_sync=True,
            commit_on_compaction=commit_on_compaction,
            goal_shared_memory=False,
            sync_timeout_seconds=10,
        )
        _write_credentials(tmp_path, service_url=f"http://127.0.0.1:{port}")
        committed_turns: list[int] = []
        for turn_index in range(1, 8):
            turn_key = f"tk-periodic-{turn_index}"
            plan = {
                "goal_id": "g-periodic",
                "agent_id": "a-periodic",
                "turn_key": turn_key,
                "transaction": {"turn_key": turn_key},
                "selected_todo": {"title": "Check the data"},
            }
            hook = turn_memory_settlement_registration(
                plan,
                runtime_root=tmp_path,
                goal_id="g-periodic",
                agent_id="a-periodic",
            )
            assert hook is not None
            compacted_now = third_turn_compacted and turn_index == 3
            out = hook.callback(
                plan,
                {
                    "result_kind": "validated_progress",
                    "primary_action": "Check the data",
                    "summary": f"Checked batch {turn_index}.",
                    "compaction_observed": compacted_now,
                    "turn_key": turn_key,
                },
                {},
            )
            assert out["status"] == "synced"
            if out["committed"]:
                committed_turns.append(turn_index)
        assert message_posts == 14
        assert committed_turns == [3, 6]
        assert len(commit_bodies) == 2
        expected_turn3_keep = 0 if (commit_on_compaction and third_turn_compacted) else 2
        assert commit_bodies[0].get("keep_recent_count") == expected_turn3_keep
        assert commit_bodies[1].get("keep_recent_count") == 2
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("commit_on_compaction", [False, True])
@pytest.mark.parametrize("turn3_failure", ["commit_503", "commit_lost_response"])
def test_replaying_recovered_turn1_never_issues_turn3_pending_periodic_commit(
    tmp_path: Path,
    commit_on_compaction: bool,
    turn3_failure: str,
) -> None:
    """Replaying an already-recovered turn 1 must never send /commit under turn 1's key when turn 3's commit is pending."""
    from loopx.capabilities.turn_memory.hooks import turn_memory_settlement_registration
    from loopx.extensions.openviking_managed_turn.runtime import _step_idempotency_key

    message_keys: list[str] = []
    commit_keys: list[str] = []
    state_flags = {"fail_turn1_assistant_once": True, "fail_turn3_commit_once": True}
    ov_session_id_seen: list[str] = []

    class _CrossTurnRecoveryHandler(BaseHTTPRequestHandler):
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
            self._send(200, {"status": "ok", "version": "0.5.8", "user_id": "owner"})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or "0")
            raw_body = self.rfile.read(length) if length else b"{}"
            payload = json.loads(raw_body.decode("utf-8") or "{}")
            idem = str(self.headers.get("X-Idempotency-Key") or "")
            if self.path.endswith("/sessions"):
                sid = str(payload.get("session_id") or "ov-sess-xturn")
                ov_session_id_seen.append(sid)
                self._send(200, {"status": "ok", "result": {"session_id": sid}})
                return
            if self.path.endswith("/messages"):
                if payload.get("role") == "assistant" and state_flags["fail_turn1_assistant_once"]:
                    state_flags["fail_turn1_assistant_once"] = False
                    self._send(503, {"status": "error", "error": "transient_assistant_503"})
                    return
                message_keys.append(idem)
                self._send(200, {"status": "ok"})
                return
            if self.path.endswith("/commit"):
                commit_keys.append(idem)
                if state_flags["fail_turn3_commit_once"]:
                    state_flags["fail_turn3_commit_once"] = False
                    if turn3_failure == "commit_503":
                        self._send(503, {"status": "error", "error": "transient_commit_503"})
                        return
                    # Simulate response lost after server accepted /commit.
                    self.connection.close()
                    return
                self._send(200, {"status": "ok", "result": {"committed": True}})
                return
            self._send(404, {"status": "error"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), _CrossTurnRecoveryHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        clear_managed_turn_memory_cache()
        _write_machine_config(
            tmp_path,
            enabled=True,
            auto_recall=False,
            auto_sync=True,
            commit_on_compaction=commit_on_compaction,
            goal_shared_memory=False,
            sync_timeout_seconds=10,
        )
        _write_credentials(tmp_path, service_url=f"http://127.0.0.1:{port}")

        def _run_turn(turn_key: str, idx: int) -> dict[str, Any]:
            plan = {
                "goal_id": "g-xturn",
                "agent_id": "a-xturn",
                "turn_key": turn_key,
                "native_session_id": "ns-xturn",
                "transaction": {"turn_key": turn_key},
                "selected_todo": {"title": f"Check batch {idx}"},
            }
            hook = turn_memory_settlement_registration(
                plan,
                runtime_root=tmp_path,
                goal_id="g-xturn",
                agent_id="a-xturn",
            )
            assert hook is not None
            return hook.callback(
                plan,
                {
                    "result_kind": "validated_progress",
                    "primary_action": f"Check batch {idx}",
                    "summary": f"Checked batch {idx}.",
                    "compaction_observed": False,
                    "turn_key": turn_key,
                },
                {},
            )

        # Turn 1 fails assistant append once, then recovers cleanly and dedupes on replay.
        t1_first = _run_turn("tk-xturn-1", 1)
        assert t1_first["status"] == "provider_unavailable"
        t1_rec = _run_turn("tk-xturn-1", 1)
        assert t1_rec["status"] == "synced" and t1_rec["committed"] is False
        t1_dup = _run_turn("tk-xturn-1", 1)
        assert t1_dup["status"] == "deduped" and t1_dup["committed"] is False

        # Turn 2 succeeds without commit.
        t2 = _run_turn("tk-xturn-2", 2)
        assert t2["status"] == "synced" and t2["committed"] is False

        # Turn 3 triggers periodic commit which fails (503) or loses response.
        t3 = _run_turn("tk-xturn-3", 3)
        expected_t3_status = "provider_unavailable" if turn3_failure == "commit_503" else "uncertain_pending"
        assert t3["status"] == expected_t3_status
        assert len(message_keys) == 6
        assert len(commit_keys) == 1
        sid = ov_session_id_seen[0]
        t1_commit_key = _step_idempotency_key(sid, "tk-xturn-1", "commit")
        t3_commit_key = _step_idempotency_key(sid, "tk-xturn-3", "commit")
        assert commit_keys == [t3_commit_key]

        # Replaying turn 1 MUST NOT send /commit under turn 1's key!
        t1_replay = _run_turn("tk-xturn-1", 1)
        assert t1_replay["status"] == "deduped"
        assert t1_replay["committed"] is False
        assert t1_replay["external_writes_performed"] is False
        assert len(message_keys) == 6
        assert commit_keys == [t3_commit_key]
        assert t1_commit_key not in commit_keys

        # Recovering turn 3 itself retries with turn 3's same key (503) or stays uncertain_pending (lost response).
        t3_replay = _run_turn("tk-xturn-3", 3)
        if turn3_failure == "commit_503":
            assert t3_replay["status"] == "synced" and t3_replay["committed"] is True
            assert commit_keys == [t3_commit_key, t3_commit_key]
        else:
            assert t3_replay["status"] == "uncertain_pending" and t3_replay["committed"] is False
            assert commit_keys == [t3_commit_key]
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("later_turns", [199, 200])
@pytest.mark.parametrize("turn3_failure", ["commit_503", "commit_lost_response"])
def test_retained_periodic_commit_honors_pending_state_on_first_replay_after_200_turns(
    tmp_path: Path,
    later_turns: int,
    turn3_failure: str,
) -> None:
    """After 199 or 200 subsequent turns evict turn 3 from synced_turn_keys, its first replay honors its pending commit."""
    from loopx.capabilities.turn_memory.hooks import turn_memory_settlement_registration
    from loopx.extensions.openviking_managed_turn.runtime import _step_idempotency_key

    message_count = 0
    commit_keys: list[str] = []
    flags = {"fail_turn3_once": True}
    session_ids: list[str] = []

    class _Boundary200Handler(BaseHTTPRequestHandler):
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
            self._send(200, {"status": "ok", "version": "0.5.8", "user_id": "owner"})

        def do_POST(self) -> None:  # noqa: N802
            nonlocal message_count
            length = int(self.headers.get("Content-Length") or "0")
            raw_body = self.rfile.read(length) if length else b"{}"
            payload = json.loads(raw_body.decode("utf-8") or "{}")
            idem = str(self.headers.get("X-Idempotency-Key") or "")
            if self.path.endswith("/sessions"):
                sid = str(payload.get("session_id") or "ov-sess-b200")
                session_ids.append(sid)
                self._send(200, {"status": "ok", "result": {"session_id": sid}})
                return
            if self.path.endswith("/messages"):
                message_count += 1
                self._send(200, {"status": "ok"})
                return
            if self.path.endswith("/commit"):
                commit_keys.append(idem)
                if flags["fail_turn3_once"]:
                    flags["fail_turn3_once"] = False
                    if turn3_failure == "commit_503":
                        self._send(503, {"status": "error", "error": "transient_503"})
                        return
                    self.connection.close()
                    return
                self._send(200, {"status": "ok", "result": {"committed": True}})
                return
            self._send(404, {"status": "error"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Boundary200Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        clear_managed_turn_memory_cache()
        _write_machine_config(
            tmp_path,
            enabled=True,
            auto_recall=False,
            auto_sync=True,
            commit_on_compaction=False,
            goal_shared_memory=False,
            sync_timeout_seconds=10,
        )
        _write_credentials(tmp_path, service_url=f"http://127.0.0.1:{port}")

        def _run_turn(turn_key: str, idx: int) -> dict[str, Any]:
            plan = {
                "goal_id": "g-b200",
                "agent_id": "a-b200",
                "turn_key": turn_key,
                "native_session_id": "ns-b200",
                "transaction": {"turn_key": turn_key},
                "selected_todo": {"title": f"Batch {idx}"},
            }
            hook = turn_memory_settlement_registration(
                plan,
                runtime_root=tmp_path,
                goal_id="g-b200",
                agent_id="a-b200",
            )
            assert hook is not None
            return hook.callback(
                plan,
                {
                    "result_kind": "validated_progress",
                    "primary_action": f"Batch {idx}",
                    "summary": f"Completed batch {idx}.",
                    "compaction_observed": False,
                    "turn_key": turn_key,
                },
                {},
            )

        assert _run_turn("tk-b200-1", 1)["status"] == "synced"
        assert _run_turn("tk-b200-2", 2)["status"] == "synced"
        t3 = _run_turn("tk-b200-3", 3)
        assert t3["status"] == ("provider_unavailable" if turn3_failure == "commit_503" else "uncertain_pending")
        t3_key = _step_idempotency_key(session_ids[0], "tk-b200-3", "commit")
        assert commit_keys == [t3_key]

        for offset in range(1, later_turns + 1):
            later = _run_turn(f"tk-b200-later-{offset}", 3 + offset)
            assert later["status"] == "synced"

        msgs_before_replay = message_count
        commits_before_replay = len(commit_keys)
        assert msgs_before_replay == 2 * (3 + later_turns)

        first_replay = _run_turn("tk-b200-3", 3)
        second_replay = _run_turn("tk-b200-3", 3)
        assert message_count == msgs_before_replay
        if turn3_failure == "commit_503":
            assert first_replay["status"] == "synced" and first_replay["committed"] is True
            assert len(commit_keys) == commits_before_replay + 1
            assert commit_keys[-1] == t3_key
            assert second_replay["status"] == "deduped" and second_replay["committed"] is False
            assert len(commit_keys) == commits_before_replay + 1
        else:
            assert first_replay["status"] == "uncertain_pending" and first_replay["committed"] is False
            assert second_replay["status"] == "uncertain_pending" and second_replay["committed"] is False
            assert len(commit_keys) == commits_before_replay
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_refresh_state_suppress_external_sinks_skips_turn_memory_until_authorized(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
) -> None:
    """refresh-state --suppress-external-sinks makes zero OpenViking calls; authorized delivery syncs once & dedupes."""
    import io
    from contextlib import redirect_stdout
    from loopx.cli_runtime import main as loopx_main
    from tests.control_plane import test_quota_settlement_cli as quota_cli_mod

    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    requests_seen: list[tuple[str, str]] = []

    class _SinkGuardHandler(BaseHTTPRequestHandler):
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
            self._send(200, {"status": "ok", "version": "0.5.8", "user_id": "owner"})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(length) if length else b"{}"
            payload = json.loads(raw.decode("utf-8") or "{}")
            if self.path.endswith("/sessions"):
                requests_seen.append(("session", str(payload.get("session_id") or "")))
                self._send(200, {"status": "ok", "result": {"session_id": payload.get("session_id") or "ov-sink"}})
                return
            if self.path.endswith("/messages"):
                requests_seen.append(("message", str(payload.get("role") or "")))
                self._send(200, {"status": "ok"})
                return
            if self.path.endswith("/commit"):
                requests_seen.append(("commit", ""))
                self._send(200, {"status": "ok", "result": {"committed": True}})
                return
            self._send(404, {"status": "error"})

    def _run_json(argv: list[str], *, expect_rc: int = 0) -> dict[str, Any]:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = loopx_main(argv)
        assert rc == expect_rc, buf.getvalue()
        return json.loads(buf.getvalue())

    server = ThreadingHTTPServer(("127.0.0.1", 0), _SinkGuardHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        for suppress_case in (True, False):
            requests_seen.clear()
            clear_managed_turn_memory_cache()
            case_root = tmp_path / f"{provider}-suppress-{suppress_case}"
            case_root.mkdir()
            project, runtime, registry = quota_cli_mod._write_fixture(case_root, provider=provider)
            _write_machine_config(
                runtime,
                enabled=True,
                auto_recall=False,
                auto_sync=True,
                commit_on_compaction=False,
                goal_shared_memory=False,
                sync_timeout_seconds=10,
            )
            _write_credentials(runtime, service_url=f"http://127.0.0.1:{port}")
            turn_id = f"turn-sink-{provider}-{suppress_case}"
            decision = _run_json([
                "--format", "json",
                "--registry", str(registry),
                "--runtime-root", str(runtime),
                "quota", "should-run",
                "--goal-id", quota_cli_mod.GOAL_ID,
                "--agent-id", quota_cli_mod.AGENT_ID,
                "--turn-instance-id", turn_id,
                "--codex-app",
                "--context-delivery", "off",
            ])
            todo_id = str((decision.get("selected_todo") or {}).get("todo_id") or "")
            assert todo_id and turn_id, decision

            base_refresh = [
                "--format", "json",
                "--registry", str(registry),
                "--runtime-root", str(runtime),
                "refresh-state",
                "--project", str(project),
                "--goal-id", quota_cli_mod.GOAL_ID,
                "--agent-id", quota_cli_mod.AGENT_ID,
                "--todo-id", todo_id,
                "--turn-instance-id", turn_id,
                "--classification", "gitless_validated_progress",
                "--delivery-batch-scale", "implementation",
                "--delivery-outcome", "outcome_progress",
                "--recommended-action", "Advance bounded validation",
                "--no-global-sync",
            ]
            if suppress_case:
                suppressed = _run_json([*base_refresh, "--suppress-external-sinks"])
                assert suppressed["ok"] is True
                assert suppressed["external_sink_delivery_authorized"] is False
                assert "turn_memory_sync" not in suppressed
                assert requests_seen == []
                # Unconfirmed retry without --resume-external-sinks is rejected with zero external writes.
                unconfirmed = _run_json(base_refresh, expect_rc=1)
                assert unconfirmed.get("error_code") == "external_delivery_resume_required"
                resume_key = str((unconfirmed.get("external_delivery") or {}).get("resume_key") or "")
                assert resume_key and requests_seen == []
                # Explicit resume with --resume-external-sinks <resume_key> delivers once, and replay dedupes.
                resumed = _run_json([*base_refresh, "--resume-external-sinks", resume_key])
                assert resumed["ok"] is True
                assert resumed["external_sink_delivery_authorized"] is True
                assert (resumed.get("turn_memory_sync") or {}).get("status") == "synced"
                assert [kind for kind, _ in requests_seen] == ["session", "message", "message"]
                replayed = _run_json([*base_refresh, "--resume-external-sinks", resume_key])
                assert replayed["ok"] is True
                assert (replayed.get("turn_memory_sync") or {}).get("status") == "deduped"
                assert [kind for kind, _ in requests_seen] == ["session", "message", "message"]
            else:
                allowed = _run_json(base_refresh)
                assert allowed["ok"] is True
                assert allowed["external_sink_delivery_authorized"] is True
                assert (allowed.get("turn_memory_sync") or {}).get("status") == "synced"
                assert [kind for kind, _ in requests_seen] == ["session", "message", "message"]

        # Combined (--suppress-external-sinks --settle-turn) and split (--suppress-external-sinks + quota spend-slot)
        # must both commit local quota spend with zero OpenViking HTTP calls until explicit resume.
        for settle_mode in ("combined", "split"):
            requests_seen.clear()
            clear_managed_turn_memory_cache()
            case_root = tmp_path / f"{provider}-spend-{settle_mode}"
            case_root.mkdir()
            project, runtime, registry = quota_cli_mod._write_fixture(case_root, provider=provider)
            _write_machine_config(
                runtime,
                enabled=True,
                auto_recall=False,
                auto_sync=True,
                commit_on_compaction=False,
                goal_shared_memory=False,
                sync_timeout_seconds=10,
            )
            _write_credentials(runtime, service_url=f"http://127.0.0.1:{port}")
            turn_id = f"turn-sink-spend-{provider}-{settle_mode}"
            decision = _run_json([
                "--format", "json",
                "--registry", str(registry),
                "--runtime-root", str(runtime),
                "quota", "should-run",
                "--goal-id", quota_cli_mod.GOAL_ID,
                "--agent-id", quota_cli_mod.AGENT_ID,
                "--turn-instance-id", turn_id,
                "--codex-app",
                "--context-delivery", "off",
            ])
            todo_id = str((decision.get("selected_todo") or {}).get("todo_id") or "")
            assert todo_id and turn_id, decision

            base_refresh = [
                "--format", "json",
                "--registry", str(registry),
                "--runtime-root", str(runtime),
                "refresh-state",
                "--project", str(project),
                "--goal-id", quota_cli_mod.GOAL_ID,
                "--agent-id", quota_cli_mod.AGENT_ID,
                "--todo-id", todo_id,
                "--turn-instance-id", turn_id,
                "--classification", "gitless_validated_progress",
                "--delivery-batch-scale", "implementation",
                "--delivery-outcome", "outcome_progress",
                "--recommended-action", "Advance bounded validation",
                "--no-global-sync",
            ]
            if settle_mode == "combined":
                settled = _run_json([*base_refresh, "--suppress-external-sinks", "--settle-turn"])
                assert settled["ok"] is True
                assert settled["external_sink_delivery_authorized"] is False
                assert "turn_memory_sync" not in settled
                assert "openviking_memory_sync" not in settled
                assert requests_seen == []
                resume_key = str((settled.get("external_delivery") or {}).get("resume_key") or "")
            else:
                suppressed = _run_json([*base_refresh, "--suppress-external-sinks"])
                assert suppressed["ok"] is True
                assert suppressed["external_sink_delivery_authorized"] is False
                assert requests_seen == []
                resume_key = str((suppressed.get("external_delivery") or {}).get("resume_key") or "")
                spent = _run_json([
                    "--format", "json",
                    "--registry", str(registry),
                    "--runtime-root", str(runtime),
                    "quota", "spend-slot",
                    "--goal-id", quota_cli_mod.GOAL_ID,
                    "--agent-id", quota_cli_mod.AGENT_ID,
                    "--todo-id", todo_id,
                    "--turn-instance-id", turn_id,
                    "--slots", "1",
                    "--source", "heartbeat",
                    "--execute",
                ])
                assert spent["ok"] is True
                assert "openviking_memory_sync" not in spent
                assert requests_seen == []
            assert resume_key
            # Explicit resume delivers once and replay dedupes under the same settlement key.
            resumed = _run_json([*base_refresh, "--resume-external-sinks", resume_key])
            assert resumed["ok"] is True
            assert resumed["external_sink_delivery_authorized"] is True
            assert (resumed.get("turn_memory_sync") or {}).get("status") == "synced"
            assert [kind for kind, _ in requests_seen] == ["session", "message", "message"]
            replayed = _run_json([*base_refresh, "--resume-external-sinks", resume_key])
            assert replayed["ok"] is True
            assert (replayed.get("turn_memory_sync") or {}).get("status") == "deduped"
            assert [kind for kind, _ in requests_seen] == ["session", "message", "message"]
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.parametrize("provider", ["file", "sqlite"])
@pytest.mark.parametrize("config_mode", ["unconfigured", "disabled"])
def test_quota_spend_slot_does_not_scan_full_rollout_log_when_turn_memory_disabled(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    config_mode: str,
) -> None:
    """Default-off and enabled=false must never add unbounded load_rollout_events reads during quota spend-slot."""
    import io
    from contextlib import redirect_stdout
    from loopx import rollout_event_log
    from loopx.cli_runtime import main as loopx_main
    from tests.control_plane import test_quota_settlement_cli as quota_cli_mod

    monkeypatch.setenv("LOOPX_USAGE_PING", "0")
    project, runtime, registry = quota_cli_mod._write_fixture(tmp_path, provider=provider)
    if config_mode == "disabled":
        _write_machine_config(
            runtime,
            enabled=False,
            auto_recall=False,
            auto_sync=False,
            commit_on_compaction=False,
            goal_shared_memory=False,
            sync_timeout_seconds=10,
        )

    def _run_json(argv: list[str]) -> dict[str, Any]:
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = loopx_main(argv)
        assert rc == 0, buf.getvalue()
        return json.loads(buf.getvalue())

    turn_id = f"turn-no-scan-{provider}-{config_mode}"
    decision = _run_json([
        "--format", "json",
        "--registry", str(registry),
        "--runtime-root", str(runtime),
        "quota", "should-run",
        "--goal-id", quota_cli_mod.GOAL_ID,
        "--agent-id", quota_cli_mod.AGENT_ID,
        "--turn-instance-id", turn_id,
        "--codex-app",
        "--context-delivery", "off",
    ])
    todo_id = str((decision.get("selected_todo") or {}).get("todo_id") or "")
    assert todo_id
    refreshed = _run_json([
        "--format", "json",
        "--registry", str(registry),
        "--runtime-root", str(runtime),
        "refresh-state",
        "--project", str(project),
        "--goal-id", quota_cli_mod.GOAL_ID,
        "--agent-id", quota_cli_mod.AGENT_ID,
        "--todo-id", todo_id,
        "--turn-instance-id", turn_id,
        "--classification", "gitless_validated_progress",
        "--delivery-batch-scale", "implementation",
        "--delivery-outcome", "outcome_progress",
        "--recommended-action", "Advance bounded validation",
        "--no-global-sync",
    ])
    assert refreshed["ok"] is True

    log_path = rollout_event_log.rollout_event_log_path(runtime, quota_cli_mod.GOAL_ID)
    extra_lines = [
        json.dumps(
            rollout_event_log.build_rollout_event(
                goal_id=quota_cli_mod.GOAL_ID,
                agent_id=quota_cli_mod.AGENT_ID,
                run_id=f"unrelated-val-{idx}",
                event_kind="validation",
                status="passed",
                summary="unrelated validation noise",
            ),
            separators=(",", ":"),
        )
        for idx in range(3000)
    ]
    with log_path.open("a", encoding="utf-8") as fh:
        fh.write("\n".join(extra_lines) + "\n")

    orig_load = rollout_event_log.load_rollout_events
    observed_calls: list[tuple[int | None, int]] = []

    def _tracking_load(path: Path, *, limit: int | None = None) -> list[dict[str, Any]]:
        rows = orig_load(path, limit=limit)
        observed_calls.append((limit, len(rows)))
        return rows

    monkeypatch.setattr(rollout_event_log, "load_rollout_events", _tracking_load)
    spent = _run_json([
        "--format", "json",
        "--registry", str(registry),
        "--runtime-root", str(runtime),
        "quota", "spend-slot",
        "--goal-id", quota_cli_mod.GOAL_ID,
        "--agent-id", quota_cli_mod.AGENT_ID,
        "--todo-id", todo_id,
        "--turn-instance-id", turn_id,
        "--slots", "1",
        "--source", "heartbeat",
        "--execute",
    ])
    assert spent["ok"] is True
    assert "openviking_memory_sync" not in spent
    unbounded_calls = [call for call in observed_calls if call[0] is None or call[1] > 1000]
    assert unbounded_calls == [], f"unexpected unbounded rollout reads when turn memory disabled: {observed_calls}"


def test_quoted_and_tilde_fenced_examples_stay_personal_while_explicit_rules_share(
    tmp_path: Path,
) -> None:
    """Tilde fences, curly single quotes, backtick fences, and curly double quotes must not trigger Goal-shared capture."""
    from loopx.capabilities.turn_memory.hooks import capture_channel_turn_memory

    commit_users: list[str] = []

    class _SharedGuardHandler(BaseHTTPRequestHandler):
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
            self._send(200, {"status": "ok", "version": "0.5.8", "user_id": "owner"})

        def do_POST(self) -> None:  # noqa: N802
            length = int(self.headers.get("Content-Length") or "0")
            raw = self.rfile.read(length) if length else b"{}"
            payload = json.loads(raw.decode("utf-8") or "{}")
            user = str(self.headers.get("X-OpenViking-User") or "")
            if self.path.endswith("/sessions"):
                self._send(200, {"status": "ok", "result": {"session_id": payload.get("session_id") or "ov-q"}})
                return
            if self.path.endswith("/messages"):
                self._send(200, {"status": "ok"})
                return
            if self.path.endswith("/commit"):
                commit_users.append(user)
                self._send(200, {"status": "ok", "result": {"committed": True}})
                return
            self._send(404, {"status": "error"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), _SharedGuardHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    try:
        clear_managed_turn_memory_cache()
        _write_machine_config(
            tmp_path,
            enabled=True,
            auto_recall=False,
            auto_sync=True,
            commit_on_compaction=False,
            goal_shared_memory=True,
            sync_timeout_seconds=10,
        )
        _write_credentials(tmp_path, service_url=f"http://127.0.0.1:{port}")
        cases = [
            ("tilde_fence", "~~~text\nalways use plain text\n~~~", False),
            ("curly_single", "The example says \u2018always use plain text\u2019 for demo output.", False),
            ("cjk_adjacent_ascii_single_en", "示例'always use plain text'供参考", False),
            ("cjk_adjacent_ascii_single_zh", "请检查'以后都要用大白话'这个示例", False),
            ("cjk_adjacent_ascii_single_contraction", "示例'please don't leak internal ids'供参考", False),
            ("backtick_fence", "```text\nalways use plain text\n```", False),
            ("curly_double", "The example says \u201calways use plain text\u201d for demo output.", False),
            ("ordinary_question", "Can you inspect the demo prompt format?", False),
            ("zh_question_default_model", "默认使用哪个模型？", False),
            ("zh_question_default_model_no_qmark", "默认使用哪个模型", False),
            ("zh_question_future_format", "以后要用哪个格式？", False),
            ("en_question_standing_rule", "What is our standing rule for headings?", False),
            ("en_question_standing_rule_no_qmark", "What is our standing rule for headings", False),
            ("en_question_always_use", "Do we always use plain text?", False),
            ("en_question_sample_outdated", "Is the sample outdated?", False),
            ("zh_explicit_rule_short_headings", "以后必须使用简短标题。", True),
            ("zh_explicit_indirect_question_verified", "后续必须写明是否已验证。", True),
            ("zh_explicit_indirect_question_repro", "以后必须说明如何复现问题。", True),
            ("zh_explicit_indirect_question_module", "以后每次汇报都要写明哪个模块受影响。", True),
            ("en_explicit_indirect_question", "From now on always explain whether checks passed and how to verify.", True),
            ("explicit_rule", "From now on always use plain text in updates.", True),
            ("explicit_contraction", "Please don't leak internal IDs in reports.", True),
        ]
        for idx, (label, text, expect_shared) in enumerate(cases):
            commit_users.clear()
            res = capture_channel_turn_memory(
                runtime_root=tmp_path,
                session={
                    "session_id": f"sess-q-{idx}",
                    "goal_id": "goal-quote-iso",
                    "managed_agent_id": "agent-quote-iso",
                },
                turn={"turn_id": f"turn-q-{idx}", "message": text},
                outbound_text=f"Reviewed {label}.",
                surface="lark_steering",
            )
            assert res is not None and res["status"] == "synced", (label, res)
            assert res["committed"] is True, (label, res)
            assert res["goal_shared_synced"] is expect_shared, (label, res, commit_users)
            if expect_shared:
                assert len(commit_users) == 2, (label, commit_users)
            else:
                assert len(commit_users) == 1, (label, commit_users)
    finally:
        server.shutdown()
        server.server_close()
