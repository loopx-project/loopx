"""Tests for Antigravity Gemini 4 Neon/Hydrogen models and owner-private project bindings."""
from __future__ import annotations

import argparse
import http.client
import json
from pathlib import Path
import threading
from typing import Any

import pytest

from loopx.capabilities.native_chat.antigravity_adapter import (
    ANTIGRAVITY_MODEL_OPTIONS,
    ANTIGRAVITY_MODEL_PLACEHOLDERS,
    AntigravityAdapter,
    offered_antigravity_model_options,
    resolve_antigravity_model_placeholder,
)
from loopx.capabilities.native_chat.conversation_bindings import ChatConversationBindings
from loopx.capabilities.native_chat.external_conversations import ChatExternalConversations
from loopx.capabilities.native_chat.project_context import (
    validate_project_executor_scope,
    validate_project_native_executor,
)
from loopx.chat.agent import CodexChatAgentError
from loopx.chat.runtime import ChatRuntimeController
from loopx.chat.store import ChatSessionStore
from loopx.cli_commands import lark_bridge


def test_antigravity_neon_and_hydrogen_placeholder_resolution_and_discovery() -> None:
    expected = {
        ("neon", "xhigh"): ("gemini-4-neon-xhigh", "MODEL_PLACEHOLDER_M535"),
        ("neon", "high"): ("gemini-4-neon-high", "MODEL_PLACEHOLDER_M532"),
        ("neon", "medium"): ("gemini-4-neon-medium", "MODEL_PLACEHOLDER_M533"),
        ("neon", "low"): ("gemini-4-neon-low", "MODEL_PLACEHOLDER_M534"),
        ("gemini-4-neon", None): ("gemini-4-neon-high", "MODEL_PLACEHOLDER_M532"),
        ("hydrogen", "xhigh"): ("gemini-4-hydrogen-xhigh", "MODEL_PLACEHOLDER_M528"),
        ("hydrogen", "high"): ("gemini-4-hydrogen-high", "MODEL_PLACEHOLDER_M525"),
        ("hydrogen", "medium"): ("gemini-4-hydrogen-medium", "MODEL_PLACEHOLDER_M526"),
        ("hydrogen", "low"): ("gemini-4-hydrogen-low", "MODEL_PLACEHOLDER_M527"),
        ("gemini-4-hydrogen", None): ("gemini-4-hydrogen-high", "MODEL_PLACEHOLDER_M525"),
    }
    for (model_arg, effort_arg), pair in expected.items():
        assert resolve_antigravity_model_placeholder(model_arg, effort_arg) == pair
        assert ANTIGRAVITY_MODEL_PLACEHOLDERS[pair[0]] == pair[1]

    option_ids = [item["id"] for item in ANTIGRAVITY_MODEL_OPTIONS]
    assert option_ids[:3] == [
        "gemini-4-argon-high",
        "gemini-4-argon-medium",
        "gemini-4-argon-low",
    ]
    assert "gemini-4-neon-xhigh" in option_ids
    assert "gemini-4-neon-high" in option_ids
    assert "gemini-4-hydrogen-xhigh" in option_ids

    # Live Antigravity LS omits `modelId` and returns placeholder-only rows.
    dynamic = [
        {"label": "Gemini 4 Neon (XHigh)", "modelOrAlias": {"model": "MODEL_PLACEHOLDER_M535"}},
        {"label": "Gemini 4 Neon (High)", "modelOrAlias": {"model": "MODEL_PLACEHOLDER_M532"}},
        {"label": "Gemini 4 Hydrogen (High)", "modelOrAlias": {"model": "MODEL_PLACEHOLDER_M525"}},
    ]
    assert resolve_antigravity_model_placeholder(
        "gemini-4-neon-high", "high", dynamic_configs=dynamic
    ) == ("gemini-4-neon-high", "MODEL_PLACEHOLDER_M532")
    offered = offered_antigravity_model_options(
        discovered={
            "url": "http://127.0.0.1:1",
            "csrf_token": "tok",
            "model_config_data": {"clientModelConfigs": dynamic},
        }
    )
    assert [item["id"] for item in offered] == [
        "gemini-4-neon-xhigh",
        "gemini-4-neon-high",
        "gemini-4-hydrogen-high",
    ]

    # Unsupported effort combinations fail closed.
    for bad_model, bad_effort in (
        ("carbon", "xhigh"),
        ("argon", "xhigh"),
        ("gemini-4-neon-high", "xhigh"),
        ("neon", "ultra"),
        ("gemini-4-unknown-high", "high"),
    ):
        with pytest.raises(CodexChatAgentError) as exc:
            resolve_antigravity_model_placeholder(bad_model, bad_effort)
        assert exc.value.error_code == "unsupported_configuration"


def test_validate_project_native_executor_allows_only_owner_private_antigravity() -> None:
    owner_write = {
        "kind": "project_workspace",
        "project_ref": "a" * 24,
        "workspace_path": "/tmp/ws",
        "audience": "bound_owner",
        "grant": "workspace_write",
    }
    validate_project_native_executor("antigravity", owner_write)
    validate_project_executor_scope(
        "antigravity",
        owner_write,
        lambda: [{"agent_id": "antigravity", "trust_scope": "read_only"}],
    )

    with pytest.raises(ValueError, match="workspace-only"):
        validate_project_native_executor(
            "antigravity", {**owner_write, "filesystem_scope": "workspace_only"}
        )
    with pytest.raises(ValueError, match="workspace write authorization"):
        validate_project_native_executor(
            "antigravity", {**owner_write, "audience": "local_owner"}
        )
    with pytest.raises(ValueError, match="workspace write authorization"):
        validate_project_native_executor(
            "antigravity", {**owner_write, "audience": "bound_group"}
        )


def test_owner_project_antigravity_binding_threads_neon_model_and_trusted_owner_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    runtime_root = tmp_path / "runtime"
    store = ChatSessionStore(runtime_root)
    controller = ChatRuntimeController(store=store, codex_bin="unused")

    projects = controller.project_contexts
    project_ref = "a" * 24
    provider_ref = "b" * 24
    operator_ref = "c" * 24
    source_ref = "d" * 24

    project_entry = {
        "kind": "project_workspace",
        "project_ref": project_ref,
        "workspace_path": str(workspace),
        "audience": "local_owner",
        "grant": "workspace_write",
    }
    monkeypatch.setattr(projects, "available", lambda: [project_entry])
    monkeypatch.setattr(projects, "workspace_grant", "workspace_write", raising=False)
    bindings = ChatConversationBindings(
        root=runtime_root,
        project_contexts=projects,
        observe=lambda transport_ref: {
            "verified": True,
            "transport_ref": transport_ref,
            "provider_ref": provider_ref,
            "operator_ref": operator_ref,
        },
    )
    monkeypatch.setattr(projects, "conversation_bindings", bindings)
    monkeypatch.setattr(
        controller,
        "capabilities",
        lambda: [
            {
                "agent_id": "antigravity",
                "available": True,
                "adapter_kind": "antigravity_ls",
                "trust_scope": "read_only",
            }
        ],
    )

    # Invalid Antigravity model fails closed at configure time.
    with pytest.raises(ValueError, match="supported Antigravity model"):
        projects.conversation_bindings.configure(
            transport_ref="personal-assistant",
            project_ref=project_ref,
            executor_endpoint_id="antigravity",
            context_kind="project",
            project_grant="workspace_write",
            executor_model="gemini-4-bogus-high",
        )

    # Configure owner-private project binding with Antigravity Neon + default workspace_write grant.
    configured = projects.conversation_bindings.configure(
        transport_ref="personal-assistant",
        project_ref=project_ref,
        executor_endpoint_id="antigravity",
        context_kind="project",
        project_grant=None,
        executor_model="gemini-4-neon-high",
        executor_reasoning_effort="high",
    )
    assert configured["executor_endpoint_id"] == "antigravity"
    assert configured["grant"] == "workspace_write"
    assert configured["executor_model"] == "gemini-4-neon-high"
    assert configured["executor_reasoning_effort"] == "high"

    started_calls: list[dict[str, Any]] = []

    class _FakeAntigravityAdapter(AntigravityAdapter):
        def __init__(self, *, model_id: str, effort: str, runtime_profile: str) -> None:
            self.upstream_thread_id = "synthetic-cascade-neon"
            self.model_id = model_id
            self.reasoning_effort = effort
            self.runtime_profile = runtime_profile
            self._closed = False

        def healthcheck(self) -> bool:
            return not self._closed

        @property
        def current_model_id(self) -> str:
            return self.model_id

        @property
        def model_settings(self) -> dict[str, Any]:
            return {"agent_reasoning_effort": self.reasoning_effort}

        def start_turn(
            self, message: str, event_sink: Any = None, **kwargs: Any
        ) -> dict[str, Any]:
            return {
                "status": "completed",
                "turn_id": "synthetic-turn",
                "response": {
                    "schema_version": "loopx_chat_agent_response_v0",
                    "message": f"ok:{message}",
                    "proposals": [],
                },
            }

        def interrupt_turn(self, turn_id: str | None = None) -> None:
            return None

        def close_session(self) -> None:
            return None

    def _fake_start(cls: Any, **kwargs: Any) -> _FakeAntigravityAdapter:
        started_calls.append(kwargs)
        model_cfg = kwargs.get("executor_model") or {}
        canonical, _ = resolve_antigravity_model_placeholder(
            model_cfg.get("model"), model_cfg.get("reasoning_effort")
        )
        return _FakeAntigravityAdapter(
            model_id=canonical,
            effort=canonical.rsplit("-", 1)[-1],
            runtime_profile=str(kwargs.get("runtime_profile")),
        )

    monkeypatch.setattr(AntigravityAdapter, "start", classmethod(_fake_start))

    external = ChatExternalConversations(controller)
    admitted = external.admit(
        binding_id=configured["binding_id"],
        source={
            "source_ref": source_ref,
            "sender_ref": operator_ref,
            "private_human_message": True,
        },
        request_ref="e" * 24,
        message="Check the workspace notes",
    )
    assert admitted["status"] == "accepted"
    assert len(started_calls) == 1
    assert started_calls[0]["runtime_profile"] == "trusted_owner"
    assert started_calls[0]["executor_model"] == {
        "model": "gemini-4-neon-high",
        "reasoning_effort": "high",
    }

    session = store.load_session(str(admitted["session_id"]))
    assert session is not None
    assert session["agent_id"] == "antigravity"
    assert session["agent_model_id"] == "gemini-4-neon-high"
    assert session["requested_agent_model_id"] == "gemini-4-neon-high"
    assert session["requested_agent_reasoning_effort"] == "high"
    ended = controller.wait_for_turn(
        session_id=str(admitted["session_id"]),
        turn_id=str(admitted["turn_id"]),
        timeout_sec=5,
    )
    assert ended["status"] == "completed"
    controller.close_session(str(admitted["session_id"]))

    # workspace_read keeps Antigravity in restricted runtime_profile.
    read_binding = projects.conversation_bindings.configure(
        transport_ref="personal-assistant",
        project_ref=project_ref,
        executor_endpoint_id="antigravity",
        context_kind="project",
        project_grant="workspace_read",
        executor_model="gemini-4-neon-xhigh",
        executor_reasoning_effort="xhigh",
    )
    assert read_binding["binding_id"] != configured["binding_id"]
    admitted_read = external.admit(
        binding_id=read_binding["binding_id"],
        source={
            "source_ref": source_ref,
            "sender_ref": operator_ref,
            "private_human_message": True,
        },
        request_ref="f" * 24,
        message="Summarize read-only",
    )
    assert admitted_read["status"] == "accepted"
    assert len(started_calls) == 2
    assert started_calls[1]["runtime_profile"] == "restricted"
    assert started_calls[1]["executor_model"] == {
        "model": "gemini-4-neon-xhigh",
        "reasoning_effort": "xhigh",
    }
    ended_read = controller.wait_for_turn(
        session_id=str(admitted_read["session_id"]),
        turn_id=str(admitted_read["turn_id"]),
        timeout_sec=5,
    )
    assert ended_read["status"] == "completed"
    controller.close_session(str(admitted_read["session_id"]))

    # Local-owner project Chat still rejects Antigravity fail-closed.
    with pytest.raises(CodexChatAgentError) as exc:
        controller._start_adapter(
            agent_id="antigravity",
            work_dir=workspace,
            goal_id=None,
            objective="",
            project_context={
                "kind": "project_workspace",
                "project_ref": project_ref,
                "workspace_path": str(workspace),
                "audience": "local_owner",
                "grant": "workspace_read",
            },
        )
    assert exc.value.error_code == "unsupported_configuration"


def test_lark_bridge_connect_cli_passes_and_verifies_executor_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    posted: list[tuple[str, str, dict[str, Any] | None]] = []
    state: dict[str, Any] = {"revision": 1, "connections": []}

    class _FakeClient:
        def __init__(self, endpoint: str) -> None:
            self.endpoint = endpoint

        def settings(self) -> dict[str, Any]:
            return state

        def request(
            self, method: str, path: str, body: dict[str, Any] | None = None
        ) -> dict[str, Any]:
            posted.append((method, path, body))
            assert body is not None
            state["revision"] += 1
            state["connections"] = [
                {
                    "binding_id": "1" * 24,
                    "app_ref": body["app_ref"],
                    "project_ref": body["project_ref"],
                    "executor_endpoint_id": body["executor_endpoint_id"],
                    "executor_model": body.get("executor_model"),
                    "executor_reasoning_effort": body.get("executor_reasoning_effort"),
                    "context_kind": body["context_kind"],
                    "audience": "owner",
                    "grant": body["project_grant"],
                }
            ]
            return {"ok": True}

    monkeypatch.setattr(lark_bridge, "NativeChatClient", _FakeClient)
    result = lark_bridge.run(
        argparse.Namespace(
            action="connect",
            endpoint="http://127.0.0.1:8767",
            app_ref="personal-assistant",
            project_ref="a" * 24,
            executor="antigravity",
            executor_model="gemini-4-neon-high",
            executor_reasoning_effort="high",
            project_grant="workspace_write",
            binding_id=None,
            revision=None,
            execute=True,
        )
    )
    assert result["ok"] is True
    assert posted == [
        (
            "POST",
            "/api/chat/lark/private-conversations?response=minimal",
            {
                "app_ref": "personal-assistant",
                "project_ref": "a" * 24,
                "executor_endpoint_id": "antigravity",
                "context_kind": "project",
                "project_grant": "workspace_write",
                "executor_model": "gemini-4-neon-high",
                "executor_reasoning_effort": "high",
            },
        )
    ]


def test_private_conversation_http_api_persists_and_projects_executor_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from loopx.chat.server import ChatHTTPServer, ChatRequestHandler
    from loopx.extensions.lark import goal_topic_runtime

    workspace = tmp_path / "workspace"
    workspace.mkdir()
    store = ChatSessionStore(tmp_path / "runtime")
    controller = ChatRuntimeController(store=store, codex_bin="unused")

    project_ref = "a" * 24
    provider_ref = "b" * 24
    operator_ref = "c" * 24
    monkeypatch.setattr(
        controller.project_contexts,
        "available",
        lambda: [
            {
                "kind": "project_workspace",
                "project_ref": project_ref,
                "workspace_path": str(workspace),
                "audience": "local_owner",
                "grant": "workspace_write",
            }
        ],
    )
    monkeypatch.setattr(controller.project_contexts, "workspace_grant", "workspace_write", raising=False)
    bindings = ChatConversationBindings(
        root=tmp_path / "runtime",
        project_contexts=controller.project_contexts,
        observe=lambda transport_ref: {
            "verified": True,
            "transport_ref": transport_ref,
            "provider_ref": provider_ref,
            "operator_ref": operator_ref,
        },
    )
    monkeypatch.setattr(controller.project_contexts, "conversation_bindings", bindings)
    monkeypatch.setattr(
        controller,
        "capabilities",
        lambda: [
            {
                "agent_id": "antigravity",
                "available": True,
                "adapter_kind": "antigravity_ls",
                "trust_scope": "read_only",
            },
            {"agent_id": "codex", "available": True},
        ],
    )
    monkeypatch.setattr(
        "loopx.chat.lark_api.build_lark_goal_topic_runtime_snapshot",
        lambda **_: {"private_profiles": {}, "profiles": {}},
    )
    monkeypatch.setattr(goal_topic_runtime, "_active_profile_configs", lambda snapshot: {})

    class _DummyRuntime:
        refreshes = 0

        def refresh(self) -> None:
            self.refreshes += 1

        def health_snapshot(self) -> dict[str, Any]:
            return {}

        def close(self) -> None:
            return None

    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.verbose = False
    server.registry_path = None
    server.runtime_root_override = None
    server.chat_store = store
    server.runtime_controller = controller
    server.lark_goal_topic_runtime = _DummyRuntime()
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    )
    thread.start()

    def _req(method: str, path: str, body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
        conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        try:
            headers = {"Origin": f"http://127.0.0.1:{server.server_port}"}
            raw = None
            if body is not None:
                headers["Content-Type"] = "application/json"
                raw = json.dumps(body)
            conn.request(method, path, body=raw, headers=headers)
            resp = conn.getresponse()
            return resp.status, json.loads(resp.read().decode("utf-8"))
        finally:
            conn.close()

    try:
        # Reject non-string executor_model cleanly with HTTP 400.
        status, err = _req(
            "POST",
            "/api/chat/lark/private-conversations?response=minimal",
            {
                "app_ref": "personal-assistant",
                "project_ref": project_ref,
                "executor_endpoint_id": "antigravity",
                "context_kind": "project",
                "project_grant": "workspace_write",
                "executor_model": 123,
            },
        )
        assert status == 400
        assert "executor_model" in str(err.get("error", ""))

        # Accept owner-private Antigravity Neon project binding and read it back via view=settings.
        status, ok = _req(
            "POST",
            "/api/chat/lark/private-conversations?response=minimal",
            {
                "app_ref": "personal-assistant",
                "project_ref": project_ref,
                "executor_endpoint_id": "antigravity",
                "context_kind": "project",
                "project_grant": "workspace_write",
                "executor_model": "gemini-4-neon-high",
                "executor_reasoning_effort": "high",
            },
        )
        assert status == 200
        assert ok == {"ok": True}

        status, settings = _req("GET", "/api/chat/lark/private-conversations?view=settings")
        assert status == 200
        assert len(settings["connections"]) == 1
        row = settings["connections"][0]
        assert row["executor_endpoint_id"] == "antigravity"
        assert row["grant"] == "workspace_write"
        assert row["executor_model"] == "gemini-4-neon-high"
        assert row["executor_reasoning_effort"] == "high"

        # Both editors saw this version. B commits after A's settings check.
        endpoint = "/api/chat/lark/private-conversations?response=minimal"
        edit = {
            "app_ref": "personal-assistant",
            "project_ref": project_ref,
            "executor_endpoint_id": "codex",
            "context_kind": "project",
            "project_grant": "workspace_write",
            "executor_model": "window-b",
            "executor_reasoning_effort": "high",
            "binding_id": row["binding_id"],
            "revision": settings["revision"],
        }
        assert _req("POST", endpoint, edit) == (200, {"ok": True})
        status, saved = _req("GET", "/api/chat/lark/private-conversations?view=settings")
        assert status == 200
        assert saved["revision"] == settings["revision"] + 1
        winner, = saved["connections"]
        assert winner["binding_id"] != edit["binding_id"]
        assert winner["executor_model"] == "window-b"
        assert winner["grant"] == "workspace_write"
        persisted = bindings.path.read_bytes()
        latest = {**edit, "binding_id": winner["binding_id"], "revision": saved["revision"]}
        for stale in (edit, {**edit, "binding_id": winner["binding_id"]},
                      {**edit, "revision": saved["revision"]}, {**latest, "project_grant": "workspace_read"}):
            status, conflict = _req("POST", endpoint, {**stale, "executor_model": "window-a"})
            assert status == 409
            assert conflict["error_code"] == "conversation_binding_conflict"
        for missing in ("revision", "binding_id", "executor_model", "executor_reasoning_effort"):
            assert _req("POST", endpoint, {k: v for k, v in latest.items() if k != missing})[0] == 400
        for malformed in (False, -1, "2", None):
            assert _req("POST", endpoint, {**latest, "revision": malformed})[0] == 400
        assert bindings.path.read_bytes() == persisted
        assert server.lark_goal_topic_runtime.refreshes == 2
    finally:
        server.shutdown()
        server.server_close()
