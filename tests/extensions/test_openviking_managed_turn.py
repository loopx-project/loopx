"""Real loopback HTTP tests for the opt-in OpenViking turn-memory extension."""
from __future__ import annotations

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
        assert recorded["ls"] == ["viking://user/owner/memories/preferences/owner"]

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
        user_id = "ark4-rsi-agent"

        def resolve_namespace(self, *, timeout_seconds: float = 3.0) -> str:
            return "ns-v058"

        def list_uris(self, uri: str, *, timeout_seconds: float = 3.0) -> list[str]:
            assert uri == "viking://user/ark4-rsi-agent/memories/preferences/owner"
            return ["viking://user/ark4-rsi-agent/memories/preferences/owner/reporting.md"]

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
                    "uri": "viking://user/ark4-rsi-agent/memories/events/2026/12/10",
                    "category": "events",
                    "score": 0.77,
                    "detail": "overview",
                    "text": "# 10\n\n## Directory navigation\n\n- [item](./item.md)",
                },
                {
                    "uri": "viking://user/ark4-rsi-agent/memories/events/2026/12/10/item.md",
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
    assert recalled["user_id"] == "ark4-rsi-agent"
    assert recalled["memories_root"] == "viking://user/ark4-rsi-agent/memories"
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
