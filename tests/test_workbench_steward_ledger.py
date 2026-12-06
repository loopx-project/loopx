"""End-to-end Python Steward S1 tests over an authenticated AF_UNIX Workbench socket."""

from __future__ import annotations

from http.server import BaseHTTPRequestHandler
import json
import os
from pathlib import Path
import socketserver
import threading
from typing import Any

import pytest

from loopx.capabilities.manager_context.inspection import (
    ManagerInspection,
    READ_TOOL,
    STEWARD_LEDGER_READ_TOOL_NAME,
    STEWARD_LEDGER_TOOLS,
    STEWARD_SESSION_READ_TOOL_NAME,
    STEWARD_SESSIONS_FIND_TOOL_NAME,
    TOOL_NAME,
)
from loopx.capabilities.manager_context.workbench_ledger import (
    WORKBENCH_STEWARD_CREDENTIAL_ENV,
    resolve_workbench_steward_credential_path,
)


class _UnixStreamServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True


def _start_fake_workbench_socket(sock_dir: Path, expected_token: str):
    socket_path = sock_dir / "calli.sock"
    calls: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def do_POST(self) -> None:  # noqa: N802
            auth = self.headers.get("Authorization", "")
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length).decode("utf-8") or "{}")
            calls.append({"auth": auth, "payload": payload})
            if auth != f"Bearer {expected_token}":
                body = json.dumps({"ok": False, "error": "unauthorized_caller_role"}).encode("utf-8")
                self.send_response(403)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return

            method = payload.get("method")
            params = payload.get("params") or {}
            if method == "steward_ledger_read":
                result = {
                    "revision": "sha256:test",
                    "ledgerCapture": True,
                    "sourceHealth": {
                        "workbenchThreads": {"status": "ok", "itemCount": 1},
                        "localSessions": {"status": "ok", "itemCount": 1},
                    },
                    "coverage": {"workbenchThreads": "complete", "localSessions": "complete"},
                    "counts": {"running": 1, "needs_user": 1, "blocked": 0, "idle_open": 0, "done_recent": 0},
                    "items": [
                        {
                            "id": "thread:th-pay",
                            "kind": "workbench_thread",
                            "phase": "needs_user",
                            "title": "支付网关重构",
                            "agent": "codex",
                            "cwd": "/repo/pay",
                            "goalId": None,
                        }
                    ],
                    "nextCursor": None,
                }
            elif method == "steward_sessions_find":
                q = params.get("query", "")
                result = {
                    "query": q,
                    "revision": "sha256:test",
                    "indexStatus": "ready",
                    "hits": [
                        {
                            "id": "local:codex:ext-cat",
                            "kind": "local_session",
                            "title": "排查黑猫告警",
                            "agent": "codex",
                            "cwd": "/repo/cat",
                            "phase": "running",
                            "snippet": f"matched:{q}",
                        }
                    ],
                }
            elif method == "steward_session_read":
                result = {
                    "id": f"local:codex:{params.get('id')}",
                    "kind": params.get("kind"),
                    "title": "排查黑猫告警",
                    "imported": False,
                    "chunks": [{"index": 0, "role": "user", "text": "帮我查黑猫 OOM"}],
                    "nextCursor": None,
                }
            else:
                result = {}

            body = json.dumps({"ok": True, "result": result}, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = _UnixStreamServer(str(socket_path), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, socket_path, calls


def _make_inspector(
    tmp_path: Path,
    *,
    owner_scope: bool = True,
    scope: str = "owner_portfolio",
):
    records: list[dict[str, Any]] = []
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"goals": [{"id": "alpha"}]}), encoding="utf-8")
    inspector = ManagerInspection(
        context={"snapshot_id": "snap-1", "scope": scope, "goals": [{"goal_id": "alpha"}]},
        registry_path=registry,
        runtime_root=tmp_path,
        owner_scope=owner_scope,
        scope_valid=lambda: True,
        record=records.append,
    )
    return inspector, records


def test_private_owner_steward_reads_ledger_search_and_transcript_over_unix_socket(monkeypatch, tmp_path):
    sock_dir = Path("/tmp") / f"wb-steward-{os.getpid()}"
    sock_dir.mkdir(parents=True, exist_ok=True)
    server, socket_path, calls = _start_fake_workbench_socket(sock_dir, "secret-sup-token")
    cred_path = tmp_path / "credential.json"
    cred_path.write_text(
        json.dumps({"socketPath": str(socket_path), "token": "secret-sup-token"}),
        encoding="utf-8",
    )
    os.chmod(cred_path, 0o600)
    monkeypatch.setenv(WORKBENCH_STEWARD_CREDENTIAL_ENV, str(cred_path))

    try:
        inspector, records = _make_inspector(tmp_path, owner_scope=True, scope="owner_portfolio")

        ledger = inspector.read(STEWARD_LEDGER_READ_TOOL_NAME, {"limit": 10})
        assert ledger["ok"] is True
        assert ledger["available"] is True
        assert ledger["view"] == "workbench_ledger"
        assert ledger["items"][0]["title"] == "支付网关重构"

        found = inspector.read(STEWARD_SESSIONS_FIND_TOOL_NAME, {"query": "猫", "limit": 5})
        assert found["ok"] is True
        assert found["hits"][0]["snippet"] == "matched:猫"

        transcript = inspector.read(
            STEWARD_SESSION_READ_TOOL_NAME,
            {"kind": "local_session", "id": "ext-cat", "agent": "codex", "mode": "recent_turns"},
        )
        assert transcript["ok"] is True
        assert transcript["imported"] is False
        assert transcript["chunks"][0]["text"] == "帮我查黑猫 OOM"

        assert len(calls) == 3
        assert len(records) == 3

        # Core Goal portfolio read via loopx_manager_read remains 100% intact.
        assert [t["name"] for t in [READ_TOOL, *STEWARD_LEDGER_TOOLS]] == [
            TOOL_NAME,
            STEWARD_LEDGER_READ_TOOL_NAME,
            STEWARD_SESSIONS_FIND_TOOL_NAME,
            STEWARD_SESSION_READ_TOOL_NAME,
        ]
    finally:
        server.shutdown()
        server.server_close()
        if socket_path.exists():
            socket_path.unlink()
        sock_dir.rmdir()


@pytest.mark.parametrize(
    "owner_scope, scope",
    [
        (False, "external_audience"),
        (True, "owner_goal"),
        (False, "owner_goal"),
    ],
)
def test_non_owner_and_goal_scoped_conversations_fail_closed_without_touching_socket(
    monkeypatch, tmp_path, owner_scope, scope
):
    monkeypatch.setenv(WORKBENCH_STEWARD_CREDENTIAL_ENV, str(tmp_path / "must-not-read.json"))
    inspector, records = _make_inspector(tmp_path, owner_scope=owner_scope, scope=scope)

    for tool_name, args in [
        (STEWARD_LEDGER_READ_TOOL_NAME, {}),
        (STEWARD_SESSIONS_FIND_TOOL_NAME, {"query": "猫"}),
        (STEWARD_SESSION_READ_TOOL_NAME, {"kind": "workbench_thread", "id": "th-1"}),
    ]:
        res = inspector.read(tool_name, args)
        assert res == {"ok": False, "error": "workbench_sessions_require_private_owner_scope"}
    assert not records


def test_forged_socket_token_returns_403_and_stopped_workbench_returns_explicit_unavailable(
    monkeypatch, tmp_path
):
    inspector, records = _make_inspector(tmp_path, owner_scope=True, scope="owner_portfolio")

    # 1. Stopped / unconfigured Workbench returns honest unavailable source_health, never empty-as-complete.
    monkeypatch.delenv(WORKBENCH_STEWARD_CREDENTIAL_ENV, raising=False)
    monkeypatch.delenv("LOOPX_WORKBENCH_DATA_DIR", raising=False)
    monkeypatch.delenv("LOOCHAT_DATA_DIR", raising=False)
    monkeypatch.delenv("WORKBENCH_STATE_DIR", raising=False)
    offline = inspector.read(STEWARD_LEDGER_READ_TOOL_NAME, {})
    assert offline["ok"] is True
    assert offline["available"] is False
    assert offline["source_health"]["workbench"]["status"] == "unavailable"
    assert offline["coverage"]["local_sessions"] == "unavailable"

    # 2. Bad bearer token gets 403 unauthorized_caller_role from Workbench socket.
    sock_dir = Path("/tmp") / f"wb-steward-acl-{os.getpid()}"
    sock_dir.mkdir(parents=True, exist_ok=True)
    server, socket_path, _ = _start_fake_workbench_socket(sock_dir, "real-token")
    cred_path = tmp_path / "forged-cred.json"
    cred_path.write_text(
        json.dumps({"socketPath": str(socket_path), "token": "wrong-worker-token"}),
        encoding="utf-8",
    )
    monkeypatch.setenv(WORKBENCH_STEWARD_CREDENTIAL_ENV, str(cred_path))
    try:
        denied = inspector.read(STEWARD_LEDGER_READ_TOOL_NAME, {})
        assert denied == {
            "ok": False,
            "view": "workbench_ledger",
            "error": "unauthorized_caller_role",
        }
    finally:
        server.shutdown()
        server.server_close()
        if socket_path.exists():
            socket_path.unlink()
        sock_dir.rmdir()


def test_invalid_steward_ledger_arguments_return_mechanical_repair_hints(tmp_path):
    inspector, records = _make_inspector(tmp_path, owner_scope=True, scope="owner_portfolio")
    bad = inspector.read(STEWARD_SESSIONS_FIND_TOOL_NAME, {"limit": 999, "extra": 1})
    assert bad["ok"] is False
    assert bad["error"] == "invalid_arguments"
    assert "unknown_argument:extra" in bad["rejected_arguments"]
    assert "query:required" in bad["rejected_arguments"]
    assert "limit:must_be_an_integer_between_1_and_50" in bad["rejected_arguments"]
    assert not records


class _FakeCodexAdapter:
    def __init__(self, thread_id: str) -> None:
        self.upstream_thread_id = thread_id
        self.current_model_id = "gpt-6.1-sol"
        self.session = type("_Session", (), {"_managed_goal_read_default": False})()

    def healthcheck(self) -> bool:
        return True

    def close_session(self) -> None:
        return None


def test_steward_local_session_tools_and_instructions_follow_core_session_scope(
    monkeypatch, tmp_path
):
    """Paired check across private global, external manager, and single-Goal scopes.

    The Core conversation_scope projection must govern workspace AGENTS.md,
    adapter objective, and dynamic tool registration identically, while the
    read-side ManagerInspection boundary still enforces independent denial.
    """
    from loopx.capabilities.manager_context.inspection import CONTEXT_TOOL_NAME, STEWARD_WORKBENCH_TOOLS
    from loopx.capabilities.native_chat.codex_adapter import (
        CodexAppServerAdapter,
        native_runtime_context,
        start_runtime_adapter,
    )
    from loopx.capabilities.native_chat.model_settings import native_adapter_configuration
    from loopx.chat_manager import (
        MANAGER_AGENT_GOAL_ID,
        MANAGER_CHANNEL_ID,
        is_private_global_manager_scope,
        manager_channel,
        manager_conversation_scope,
        manager_workspace,
    )
    from loopx.chat_runtime import ChatRuntimeController
    from loopx.chat_store import ChatSessionStore
    from loopx.control_plane.collaboration import conversation_scope

    runtime_root = tmp_path / "runtime"
    store = ChatSessionStore(runtime_root)
    runtime = ChatRuntimeController(store=store, codex_bin="codex")
    monkeypatch.setattr(
        runtime,
        "capabilities",
        lambda: [
            {
                "agent_id": "codex",
                "available": True,
                "adapter_kind": "codex_app_server",
            }
        ],
    )
    starts: list[dict[str, Any]] = []

    def _capture_start(**kwargs: Any) -> _FakeCodexAdapter:
        starts.append(kwargs)
        return _FakeCodexAdapter(f"thr-{len(starts)}")

    monkeypatch.setattr(CodexAppServerAdapter, "start", _capture_start)

    local_tool_names = [
        STEWARD_LEDGER_READ_TOOL_NAME,
        STEWARD_SESSIONS_FIND_TOOL_NAME,
        STEWARD_SESSION_READ_TOOL_NAME,
    ]

    sock_dir = Path("/tmp") / f"wb-steward-scope-{os.getpid()}"
    sock_dir.mkdir(parents=True, exist_ok=True)
    fixture_cred = f"wb-scope-fixture-{os.getpid()}"
    server, socket_path, calls = _start_fake_workbench_socket(sock_dir, fixture_cred)
    cred_path = tmp_path / "scope-credential.json"
    cred_path.write_text(
        json.dumps({"socketPath": str(socket_path), "token": fixture_cred}),
        encoding="utf-8",
    )
    os.chmod(cred_path, 0o600)
    monkeypatch.setenv(WORKBENCH_STEWARD_CREDENTIAL_ENV, str(cred_path))

    try:
        # 1. Private global manager channel -> receives all 3 local-session tools,
        # workspace AGENTS.md instructions (deduplicated out of objective under
        # trusted_owner), and can read the local session transcript through
        # ManagerInspection.
        private_session, _ = runtime.open_session(
            goal_id=MANAGER_AGENT_GOAL_ID,
            agent_id="codex",
            work_dir=tmp_path,
            objective="manager",
            mode="new",
            channel_id=MANAGER_CHANNEL_ID,
        )
        private_scope = conversation_scope(private_session)
        assert is_private_global_manager_scope(private_scope) is True
        private_start = starts[-1]
        private_tool_names = [t["name"] for t in (private_start["dynamic_tools"] or [])]
        assert private_tool_names == [TOOL_NAME, *[t["name"] for t in STEWARD_WORKBENCH_TOOLS]]
        assert private_start["workspace_instructions_loaded"] is True
        assert private_start["objective"] == ""
        private_agents_md = (Path(private_start["work_dir"]) / "AGENTS.md").read_text(
            encoding="utf-8"
        )
        for name in local_tool_names:
            assert name in private_agents_md

        private_inspector, private_records = _make_inspector(
            tmp_path, owner_scope=True, scope="owner_global"
        )
        transcript = private_inspector.read(
            STEWARD_SESSION_READ_TOOL_NAME,
            {"kind": "local_session", "id": "ext-cat", "agent": "codex", "mode": "recent_turns"},
        )
        assert transcript["ok"] is True
        assert transcript["imported"] is False
        assert transcript["chunks"][0]["text"] == "帮我查黑猫 OOM"
        assert len(calls) == 1
        assert len(private_records) == 1

        # 2. Normal external manager channel -> only loopx_manager_read, zero
        # local-session tools or instructions, and read-side denial still holds.
        external_channel = manager_channel(provider="lark", audience="external-room-1")
        external_session, _ = runtime.open_session(
            goal_id=MANAGER_AGENT_GOAL_ID,
            agent_id="codex",
            work_dir=tmp_path,
            objective="manager",
            mode="new",
            channel_id=external_channel,
        )
        external_scope = conversation_scope(external_session)
        assert external_scope["kind"] == "external_audience"
        assert is_private_global_manager_scope(external_scope) is False
        external_start = starts[-1]
        external_tool_names = [t["name"] for t in (external_start["dynamic_tools"] or [])]
        assert external_tool_names == [TOOL_NAME]
        external_agents_md = (Path(external_start["work_dir"]) / "AGENTS.md").read_text(
            encoding="utf-8"
        )
        for name in local_tool_names:
            assert name not in external_start["objective"]
            assert name not in external_agents_md

        # Even a bound-steward external profile running with trusted_owner host
        # tools stays external_audience and must not receive local-session tools.
        bound_external_profile = {
            **runtime.manager_runtime_profile(MANAGER_CHANNEL_ID),
            "runtime_profile": "trusted_owner",
            "conversation_scope": {
                "kind": "external_audience",
                "goal_ids": [],
                "private_conversation": False,
                "bound_steward": True,
            },
        }
        cfg_profile, cfg_obj, cfg_model = native_adapter_configuration(
            runtime,
            agent_id="codex",
            goal_id=MANAGER_AGENT_GOAL_ID,
            objective="manager",
            manager_runtime=bound_external_profile,
            executor_model=None,
            agent_config=None,
            execution_mode=False,
        )
        start_runtime_adapter(
            runtime,
            work_dir=tmp_path,
            goal_id=MANAGER_AGENT_GOAL_ID,
            native_context=native_runtime_context(
                runtime,
                goal_id=MANAGER_AGENT_GOAL_ID,
                objective=cfg_obj,
                manager_profile=cfg_profile,
                project_coordination=False,
                execution_mode=False,
            ),
            manager_profile=cfg_profile,
            model_config=cfg_model,
            history=None,
            resume_thread_id=None,
            execution_mode=False,
            project_context=None,
            project_coordination=False,
            loopx_tools=False,
            codex_home_override=None,
            read_only_review=False,
            metadata_review_context=None,
            answer_review_context=None,
        )
        bound_start = starts[-1]
        assert [t["name"] for t in (bound_start["dynamic_tools"] or [])] == [TOOL_NAME]
        for name in local_tool_names:
            assert name not in bound_start["objective"]

        external_inspector, external_records = _make_inspector(
            tmp_path, owner_scope=False, scope="external_goal_scope"
        )
        for tool_name, args in [
            (STEWARD_LEDGER_READ_TOOL_NAME, {}),
            (STEWARD_SESSIONS_FIND_TOOL_NAME, {"query": "猫"}),
            (STEWARD_SESSION_READ_TOOL_NAME, {"kind": "local_session", "id": "ext-cat"}),
        ]:
            assert external_inspector.read(tool_name, args) == {
                "ok": False,
                "error": "workbench_sessions_require_private_owner_scope",
            }
        assert not external_records
        assert len(calls) == 1

        # 3. Single-Goal scope -> only loopx_context_read, zero local-session
        # tools or instructions, even if passed directly to adapter/workspace helpers.
        goal_session, _ = runtime.open_session(
            goal_id="alpha",
            agent_id="codex",
            work_dir=tmp_path,
            objective="Focus only on goal alpha.",
            mode="new",
            channel_id="goal.alpha",
        )
        goal_scope = conversation_scope(goal_session)
        assert goal_scope["kind"] == "owner_goal"
        assert is_private_global_manager_scope(goal_scope) is False
        goal_start = starts[-1]
        assert [t["name"] for t in (goal_start["dynamic_tools"] or [])] == [CONTEXT_TOOL_NAME]
        for name in local_tool_names:
            assert name not in goal_start["objective"]

        goal_ws = manager_workspace(store.root, "goal.alpha", runtime_profile="trusted_owner")
        goal_agents_md = (goal_ws / "AGENTS.md").read_text(encoding="utf-8")
        for name in local_tool_names:
            assert name not in goal_agents_md

        goal_profile = {
            **runtime.manager_runtime_profile(MANAGER_CHANNEL_ID),
            "conversation_scope": manager_conversation_scope(
                channel_id="goal.alpha", goal_id="alpha"
            ),
        }
        g_profile, g_obj, g_model = native_adapter_configuration(
            runtime,
            agent_id="codex",
            goal_id=MANAGER_AGENT_GOAL_ID,
            objective="manager",
            manager_runtime=goal_profile,
            executor_model=None,
            agent_config=None,
            execution_mode=False,
        )
        start_runtime_adapter(
            runtime,
            work_dir=tmp_path,
            goal_id=MANAGER_AGENT_GOAL_ID,
            native_context=native_runtime_context(
                runtime,
                goal_id=MANAGER_AGENT_GOAL_ID,
                objective=g_obj,
                manager_profile=g_profile,
                project_coordination=False,
                execution_mode=False,
            ),
            manager_profile=g_profile,
            model_config=g_model,
            history=None,
            resume_thread_id=None,
            execution_mode=False,
            project_context=None,
            project_coordination=False,
            loopx_tools=False,
            codex_home_override=None,
            read_only_review=False,
            metadata_review_context=None,
            answer_review_context=None,
        )
        goal_mgr_start = starts[-1]
        assert [t["name"] for t in (goal_mgr_start["dynamic_tools"] or [])] == [TOOL_NAME]
        for name in local_tool_names:
            assert name not in goal_mgr_start["objective"]

        goal_inspector, goal_records = _make_inspector(
            tmp_path, owner_scope=True, scope="owner_goal"
        )
        for tool_name, args in [
            (STEWARD_LEDGER_READ_TOOL_NAME, {}),
            (STEWARD_SESSIONS_FIND_TOOL_NAME, {"query": "猫"}),
            (STEWARD_SESSION_READ_TOOL_NAME, {"kind": "local_session", "id": "ext-cat"}),
        ]:
            assert goal_inspector.read(tool_name, args) == {
                "ok": False,
                "error": "workbench_sessions_require_private_owner_scope",
            }
        assert not goal_records
        assert len(calls) == 1
    finally:
        runtime.close()
        server.shutdown()
        server.server_close()
        if socket_path.exists():
            socket_path.unlink()
        sock_dir.rmdir()


def test_resolve_workbench_steward_credential_path_prefers_loopx_and_falls_back_to_legacy(
    tmp_path: Path,
) -> None:
    new_data = tmp_path / "new-data"
    old_data = tmp_path / "old-data"
    new_cred = new_data / "steward" / "credential.json"
    old_cred = old_data / "steward" / "credential.json"
    new_cred.parent.mkdir(parents=True)
    old_cred.parent.mkdir(parents=True)
    new_cred.write_text("{}", encoding="utf-8")
    old_cred.write_text("{}", encoding="utf-8")

    # Canonical LOOPX_WORKBENCH_DATA_DIR wins over legacy LOOCHAT_DATA_DIR.
    assert (
        resolve_workbench_steward_credential_path(
            {
                "LOOPX_WORKBENCH_DATA_DIR": str(new_data),
                "LOOCHAT_DATA_DIR": str(old_data),
            },
        )
        == new_cred
    )
    # Legacy LOOCHAT_DATA_DIR still resolves when canonical env is unset.
    assert (
        resolve_workbench_steward_credential_path({"LOOCHAT_DATA_DIR": str(old_data)})
        == old_cred
    )

    # XDG_STATE_HOME prefers loopx-workbench and falls back to legacy loochat-workbench.
    xdg_state = tmp_path / "xdg-state"
    legacy_state_cred = xdg_state / "loochat-workbench" / "data" / "steward" / "credential.json"
    legacy_state_cred.parent.mkdir(parents=True)
    legacy_state_cred.write_text("{}", encoding="utf-8")
    assert (
        resolve_workbench_steward_credential_path({"XDG_STATE_HOME": str(xdg_state)})
        == legacy_state_cred
    )

    canonical_state_cred = xdg_state / "loopx-workbench" / "data" / "steward" / "credential.json"
    canonical_state_cred.parent.mkdir(parents=True)
    canonical_state_cred.write_text("{}", encoding="utf-8")
    assert (
        resolve_workbench_steward_credential_path({"XDG_STATE_HOME": str(xdg_state)})
        == canonical_state_cred
    )
