"""Bidirectional Steward-coupled owner-private project assistant switching tests.

Verifies that switching `steward_executor` (`codex -> antigravity -> codex`) moves
both Steward and coupled owner-private writable project assistant bindings/sessions
together while preserving `binding_id`, `session_id`, `messages.jsonl` transcript
history, `upstream_context_history` provenance, cross-executor transcript reader
pointers, quota recovery onto Antigravity, and strict isolation of `audience="group"`
and `workspace_read` project bindings.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace

import pytest

from loopx.capabilities.machine_configuration.builtins import (
    build_builtin_machine_configuration_registry,
)
from loopx.capabilities.machine_configuration.store import configure_machine_configuration
from loopx.capabilities.native_chat.antigravity_adapter import AntigravityAdapter
from loopx.capabilities.native_chat.conversation_bindings import ChatConversationBindings
from loopx.capabilities.native_chat.external_conversations import ChatExternalConversations
from loopx.capabilities.native_chat.project_context import ChatProjectContexts
from loopx.chat import machine_configuration_api
from loopx.chat_runtime import ChatRuntimeController
from loopx.chat_store import ChatSessionStore


def _configure_steward_executor(
    runtime_root: Path,
    *,
    endpoint: str,
    model: str,
    effort: str = "high",
    policy: str = "flexible",
    endpoint_models: dict[str, dict[str, str]] | None = None,
) -> dict[str, object]:
    document = {
        "schema_version": "loopx_machine_configuration_v0",
        "namespaces": {
            "steward_executor": {
                "schema_version": "steward_executor_machine_defaults_v1",
                "selection_policy": policy,
                "eligible_endpoints": ["antigravity", "codex"] if policy == "flexible" else [],
                "executor_endpoint": endpoint,
                "executor_model": model,
                "executor_reasoning_effort": effort,
                **(
                    {"endpoint_models": endpoint_models}
                    if endpoint_models is not None
                    else {}
                ),
            }
        },
    }
    registry = build_builtin_machine_configuration_registry()
    preview = configure_machine_configuration(
        runtime_root=runtime_root,
        configuration=document,
        registry=registry,
        execute=False,
    )
    applied = configure_machine_configuration(
        runtime_root=runtime_root,
        configuration=document,
        registry=registry,
        execute=True,
        expected_plan_revision=str(preview["plan_revision"]),
    )
    assert applied["readback_verified"] is True
    return applied


class _StubAdapter:
    def __init__(self, index: int, agent_id: str, model_id: str, effort: str = "high") -> None:
        self.upstream_thread_id = f"{agent_id}-thread-{index}"
        self.adapter_kind = "codex_app_server" if agent_id == "codex" else "antigravity_ls"
        self.current_model_id = model_id
        self.model_settings = {
            "agent_reasoning_effort": effort,
            "agent_service_tier": None,
        }
        self.closed = False

    def healthcheck(self) -> bool:
        return not self.closed

    def close_session(self) -> None:
        self.closed = True


def _install_routing_stubs(monkeypatch: pytest.MonkeyPatch, runtime: ChatRuntimeController) -> None:
    parent = ModuleType("loopx_codex_provider_routing")
    module = ModuleType("loopx_codex_provider_routing.native")

    class _Accounts:
        def __init__(self, path: Path) -> None:
            assert path == runtime.coordination_runtime_root

        def model_transport(self, **_kwargs: object) -> None:
            return None

        def conversation_epoch(self, **_kwargs: object) -> tuple[str, str]:
            return ("epoch-1", "slot-primary")

        def steward_route(
            self,
            *,
            primary: str,
            pool: list[str],
            current: str,
            primary_capacity: dict[str, object] | None,
            fallback_capacity: dict[str, object] | None = None,
            blocked_primary: object = None,
            **_kwargs: object,
        ) -> dict[str, object]:
            assert set(pool) == {"antigravity", "codex"}
            if primary == "antigravity" and primary_capacity is None:
                return {"endpoint": None, "blocked_primary": blocked_primary}
            return {"endpoint": primary, "blocked_primary": None}

    module.NativeAccounts = _Accounts  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, parent.__name__, parent)
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr(
        AntigravityAdapter,
        "endpoint_model_capacity",
        staticmethod(
            lambda *, model_id, **_kw: {
                "observed_at": datetime.now(timezone.utc).timestamp(),
                "account_ref": "b" * 64,
                "model_id": model_id,
                "execution_id": "probe-1",
                "remaining_fraction": 0.99,
                "reset_time": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
                "quota_exhausted": False,
                "normal_completion": True,
            }
        ),
    )


def _build_coupled_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[
    Path,
    ChatSessionStore,
    ChatRuntimeController,
    ChatConversationBindings,
    dict[str, dict[str, object]],
    list[tuple[dict[str, object], _StubAdapter]],
]:
    runtime_root = tmp_path / "runtime"
    steward_ws = tmp_path / "steward-workspace"
    project_ws = tmp_path / "assistant-workspace"
    group_ws = tmp_path / "community-workspace"
    readonly_ws = tmp_path / "readonly-workspace"
    for directory in (steward_ws, project_ws, group_ws, readonly_ws):
        directory.mkdir(parents=True, exist_ok=True)

    _configure_steward_executor(
        runtime_root,
        endpoint="codex",
        model="gpt-6.3-astra",
        effort="high",
        policy="flexible",
        endpoint_models={
            "codex": {"model": "gpt-6.3-astra", "reasoning_effort": "high"},
            "antigravity": {"model": "gemini-4-carbon-high", "reasoning_effort": "high"},
        },
    )
    store = ChatSessionStore(runtime_root)
    project_contexts = ChatProjectContexts(
        [steward_ws, project_ws, group_ws, readonly_ws],
        workspace_grant="workspace_write",
    )
    identities = {
        "steward-app": ("1" * 24, "2" * 24),
        "assistant-app": ("3" * 24, "4" * 24),
        "community-app": ("5" * 24, "6" * 24),
        "readonly-app": ("7" * 24, "8" * 24),
    }

    def _observe(profile: str) -> dict[str, object]:
        provider_ref, operator_ref = identities[profile]
        return {
            "verified": True,
            "transport_ref": profile,
            "provider_ref": provider_ref,
            "operator_ref": operator_ref,
        }

    bindings = ChatConversationBindings(
        root=store.root,
        project_contexts=project_contexts,
        observe=_observe,
        observe_group=_observe,
    )
    project_contexts.conversation_bindings = bindings
    runtime = ChatRuntimeController(
        store=store,
        codex_bin="codex",
        project_contexts=project_contexts,
    )
    bindings.controller = runtime
    monkeypatch.setattr(
        runtime,
        "capabilities",
        lambda: [
            {
                "agent_id": "codex",
                "available": True,
                "adapter_kind": "codex_app_server",
                "trust_scope": "read_only",
            },
            {
                "agent_id": "antigravity",
                "available": True,
                "adapter_kind": "antigravity_ls",
                "trust_scope": "workspace_write",
            },
        ],
    )
    starts: list[tuple[dict[str, object], _StubAdapter]] = []

    def _start_adapter(**kwargs: object) -> _StubAdapter:
        agent_id = str(kwargs["agent_id"])
        exec_model = kwargs.get("executor_model") or kwargs.get("agent_config") or {}
        if isinstance(exec_model, dict) and exec_model.get("model"):
            model_id = str(exec_model["model"])
            effort = str(exec_model.get("reasoning_effort") or "high")
        else:
            model_id = "gemini-4-carbon-high" if agent_id == "antigravity" else "gpt-6.3-astra"
            effort = "high"
        adapter = _StubAdapter(len(starts), agent_id, model_id, effort)
        starts.append((dict(kwargs), adapter))
        return adapter

    monkeypatch.setattr(runtime, "_start_adapter", _start_adapter)
    monkeypatch.setattr(
        runtime,
        "_observed_model_settings",
        lambda adapter, *_args, **_kw: dict(adapter.model_settings),
    )
    _install_routing_stubs(monkeypatch, runtime)

    refs_by_name = {Path(row["workspace_path"]).name: row["project_ref"] for row in project_contexts.available()}
    steward_binding = bindings.configure(
        transport_ref="steward-app",
        project_ref=refs_by_name["steward-workspace"],
        executor_endpoint_id="codex",
        context_kind="steward",
        goal_scope="selected",
    )
    assistant_binding = bindings.configure(
        transport_ref="assistant-app",
        project_ref=refs_by_name["assistant-workspace"],
        executor_endpoint_id="codex",
        context_kind="project",
        project_grant="workspace_write",
        executor_model="gpt-6.3-astra",
        executor_reasoning_effort="high",
    )
    group_ref = "9" * 24
    community_binding = bindings.configure(
        transport_ref="community-app",
        project_ref=refs_by_name["community-workspace"],
        executor_endpoint_id="codex",
        context_kind="project",
        project_grant="workspace_write",
        audience="group",
        group_refs=[group_ref],
        available_group_refs=[group_ref],
    )
    readonly_binding = bindings.configure(
        transport_ref="readonly-app",
        project_ref=refs_by_name["readonly-workspace"],
        executor_endpoint_id="codex",
        context_kind="project",
        project_grant="workspace_read",
    )
    return (
        runtime_root,
        store,
        runtime,
        bindings,
        {
            "steward": dict(steward_binding),
            "assistant": dict(assistant_binding),
            "community": dict(community_binding),
            "readonly": dict(readonly_binding),
        },
        starts,
    )


def test_proactive_machine_config_switch_bidirectionally_transitions_steward_and_coupled_assistant(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime_root, store, runtime, bindings, created_bindings, starts = _build_coupled_environment(
        tmp_path, monkeypatch
    )
    steward_binding = created_bindings["steward"]
    assistant_binding = created_bindings["assistant"]
    community_binding = created_bindings["community"]
    readonly_binding = created_bindings["readonly"]

    steward_source = {
        "source_ref": "a" * 24,
        "sender_ref": steward_binding["operator_ref"],
        "private_human_message": True,
    }
    assistant_source = {
        "source_ref": "b" * 24,
        "sender_ref": assistant_binding["operator_ref"],
        "private_human_message": True,
    }
    group_source = {
        "source_ref": "c" * 24,
        "sender_ref": "d" * 24,
        "group_ref": "9" * 24,
        "topic_ref": "c" * 24,
        "group_human_message": True,
        "private_human_message": False,
    }
    readonly_source = {
        "source_ref": "e" * 24,
        "sender_ref": readonly_binding["operator_ref"],
        "private_human_message": True,
    }

    steward_session, _ = runtime.open_session(
        goal_id=None,
        agent_id="codex",
        work_dir=Path("."),
        objective="",
        mode="resume_latest",
        conversation_binding_id=str(steward_binding["binding_id"]),
        source_context=steward_source,
    )
    assistant_session, _ = runtime.open_session(
        goal_id=None,
        agent_id="codex",
        work_dir=Path("."),
        objective="",
        mode="resume_latest",
        conversation_binding_id=str(assistant_binding["binding_id"]),
        source_context=assistant_source,
        agent_model_id="gpt-6.3-astra",
        agent_reasoning_effort="high",
    )
    community_session, _ = runtime.open_session(
        goal_id=None,
        agent_id="codex",
        work_dir=Path("."),
        objective="",
        mode="resume_latest",
        conversation_binding_id=str(community_binding["binding_id"]),
        source_context=group_source,
    )
    readonly_session, _ = runtime.open_session(
        goal_id=None,
        agent_id="codex",
        work_dir=Path("."),
        objective="",
        mode="resume_latest",
        conversation_binding_id=str(readonly_binding["binding_id"]),
        source_context=readonly_source,
    )

    assistant_sid = assistant_session["session_id"]
    steward_sid = steward_session["session_id"]
    orig_assistant_thread = assistant_session["upstream_thread_id"]
    orig_steward_thread = steward_session["upstream_thread_id"]

    # Seed realistic conversation history, observed model, and a stale usage_limit_exceeded error on the assistant session.
    store.append_message(assistant_sid, role="user", text="Summarize current notes architecture.")
    store.append_message(assistant_sid, role="agent", text="Indexed three workspace sections.")
    store.update_session(
        assistant_sid,
        agent_model_id="gpt-6.3-astra",
        last_error_code="usage_limit_exceeded",
    )
    original_messages = store.messages(assistant_sid)

    # Exercise the actual MachineConfigurationRequestMixin apply handler to switch codex -> antigravity.
    responses: list[tuple[int, dict[str, object]]] = []

    class _Handler(machine_configuration_api.MachineConfigurationRequestMixin):
        def __init__(self, body: dict[str, object]) -> None:
            self.server = SimpleNamespace(runtime_root=runtime_root, runtime_controller=runtime)
            self._body = body

        def _read_json(self) -> dict[str, object]:
            return self._body

        def _send_json(self, payload: dict[str, object], *, status: int = 200) -> None:
            responses.append((status, payload))

        def _send_error(self, message: str, *, status: int, error_code: str, **_kw: object) -> None:
            raise AssertionError(f"unexpected API error {status} {error_code}: {message}")

    ag_namespace = {
        "schema_version": "steward_executor_machine_defaults_v1",
        "selection_policy": "flexible",
        "eligible_endpoints": ["antigravity", "codex"],
        "executor_endpoint": "antigravity",
        "executor_model": "gemini-4-carbon-high",
        "executor_reasoning_effort": "high",
        "endpoint_models": {
            "antigravity": {"model": "gemini-4-carbon-high", "reasoning_effort": "high"},
            "codex": {"model": "gpt-6.3-astra", "reasoning_effort": "high"},
        },
    }
    _Handler({"namespace": "steward_executor", "namespace_configuration": ag_namespace})._machine_configuration_update(
        execute=False
    )
    plan_rev_ag = str(responses[-1][1]["plan_revision"])
    _Handler(
        {
            "namespace": "steward_executor",
            "namespace_configuration": ag_namespace,
            "expected_plan_revision": plan_rev_ag,
        }
    )._machine_configuration_update(execute=True)
    assert responses[-1][0] == 200

    # 1. Verify bindings updated in-place without changing binding_id, while group & read-only stayed on codex.
    after_ag_bindings = {row["transport_ref"]: row for row in bindings.read()["bindings"]}
    assert after_ag_bindings["steward-app"]["binding_id"] == steward_binding["binding_id"]
    assert after_ag_bindings["steward-app"]["executor_endpoint_id"] == "antigravity"
    assert after_ag_bindings["assistant-app"]["binding_id"] == assistant_binding["binding_id"]
    assert after_ag_bindings["assistant-app"]["executor_endpoint_id"] == "antigravity"
    assert after_ag_bindings["assistant-app"]["executor_model"] == "gemini-4-carbon-high"
    assert after_ag_bindings["assistant-app"]["executor_reasoning_effort"] == "high"
    assert after_ag_bindings["community-app"]["executor_endpoint_id"] == "codex"
    assert after_ag_bindings["readonly-app"]["executor_endpoint_id"] == "codex"

    # 2. Verify assistant & Steward sessions switched in-place, preserving session_id, transcript, and provenance.
    assistant_on_ag = store.load_session(assistant_sid)
    steward_on_ag = store.load_session(steward_sid)
    assert assistant_on_ag is not None and steward_on_ag is not None
    assert assistant_on_ag["agent_id"] == "antigravity"
    assert assistant_on_ag["executor_endpoint_id"] == "antigravity"
    assert assistant_on_ag["adapter_kind"] == "antigravity_ls"
    assert assistant_on_ag["upstream_mode"] == "default"
    assert assistant_on_ag["agent_model_id"] == "gemini-4-carbon-high"
    assert assistant_on_ag["requested_agent_model_id"] is None
    assert assistant_on_ag["last_error_code"] is None
    assert assistant_on_ag["upstream_thread_id"] != orig_assistant_thread
    assert assistant_on_ag["upstream_context_history"] == [
        {
            "thread_id": orig_assistant_thread,
            "manager_context_version": None,
            "agent_id": "codex",
            "agent_model_id": "gpt-6.3-astra",
        }
    ]
    assert steward_on_ag["agent_id"] == "antigravity"
    assert steward_on_ag["upstream_context_history"][-1]["thread_id"] == orig_steward_thread
    assert store.messages(assistant_sid) == original_messages
    assert (store.load_session(community_session["session_id"]) or {})["agent_id"] == "codex"
    assert (store.load_session(readonly_session["session_id"]) or {})["agent_id"] == "codex"

    # Verify rollover history and local transcript reader pointer were passed to Antigravity adapter.
    ag_project_starts = [
        kwargs
        for kwargs, _ in starts
        if kwargs["agent_id"] == "antigravity" and kwargs.get("project_context") is not None
    ]
    assert len(ag_project_starts) == 1
    assert ag_project_starts[0]["history"] == [
        {"role": "user", "content": "Summarize current notes architecture."},
        {"role": "assistant", "content": "Indexed three workspace sections."},
    ]
    assert "messages.jsonl" in str(ag_project_starts[0]["objective"])

    ag_assistant_thread = assistant_on_ag["upstream_thread_id"]
    store.append_message(assistant_sid, role="user", text="Continue on Antigravity.")
    store.append_message(assistant_sid, role="agent", text="Completed on Antigravity.")

    # 3. Switch back antigravity -> codex via MachineConfigurationRequestMixin and verify full A -> B -> A roundtrip!
    codex_namespace = {
        **ag_namespace,
        "executor_endpoint": "codex",
        "executor_model": "gpt-6.3-astra",
        "executor_reasoning_effort": "high",
    }
    _Handler(
        {"namespace": "steward_executor", "namespace_configuration": codex_namespace}
    )._machine_configuration_update(execute=False)
    plan_rev_codex = str(responses[-1][1]["plan_revision"])
    _Handler(
        {
            "namespace": "steward_executor",
            "namespace_configuration": codex_namespace,
            "expected_plan_revision": plan_rev_codex,
        }
    )._machine_configuration_update(execute=True)

    after_codex_bindings = {row["transport_ref"]: row for row in bindings.read()["bindings"]}
    assert after_codex_bindings["steward-app"]["binding_id"] == steward_binding["binding_id"]
    assert after_codex_bindings["steward-app"]["executor_endpoint_id"] == "codex"
    assert after_codex_bindings["assistant-app"]["binding_id"] == assistant_binding["binding_id"]
    assert after_codex_bindings["assistant-app"]["executor_endpoint_id"] == "codex"
    assert after_codex_bindings["assistant-app"]["executor_model"] == "gpt-6.3-astra"

    assistant_back_on_codex = store.load_session(assistant_sid)
    assert assistant_back_on_codex is not None
    assert assistant_back_on_codex["agent_id"] == "codex"
    assert assistant_back_on_codex["executor_endpoint_id"] == "codex"
    assert assistant_back_on_codex["adapter_kind"] == "codex_app_server"
    assert assistant_back_on_codex["upstream_mode"] == "chat"
    assert assistant_back_on_codex["agent_model_id"] == "gpt-6.3-astra"
    assert [entry["agent_id"] for entry in assistant_back_on_codex["upstream_context_history"]] == [
        "codex",
        "antigravity",
    ]
    assert assistant_back_on_codex["upstream_context_history"][-1]["thread_id"] == ag_assistant_thread
    assert len(store.messages(assistant_sid)) == 4

    codex_return_starts = [
        kwargs
        for kwargs, _ in starts
        if kwargs["agent_id"] == "codex"
        and kwargs.get("project_context") == assistant_on_ag["project_context"]
        and kwargs.get("resume_thread_id") is None
        and kwargs.get("history")
    ]
    assert len(codex_return_starts) == 1
    assert isinstance(codex_return_starts[0]["history"], list)
    assert len(codex_return_starts[0]["history"]) == 4
    assert "messages.jsonl" in str(codex_return_starts[0]["objective"])
    runtime.close()


def test_turn_time_coupled_assistant_route_switches_busy_or_unreconciled_session_and_preserves_admitted_source(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime_root, store, runtime, bindings, created_bindings, starts = _build_coupled_environment(
        tmp_path, monkeypatch
    )
    assistant_binding = created_bindings["assistant"]
    assistant_source = {
        "source_ref": "f" * 24,
        "sender_ref": assistant_binding["operator_ref"],
        "private_human_message": True,
    }
    ext = ChatExternalConversations.for_controller(runtime)
    monkeypatch.setattr(runtime, "resume_session_queue", lambda **_: None)

    first = ext.admit(
        binding_id=str(assistant_binding["binding_id"]),
        source=assistant_source,
        request_ref="1" * 24,
        message="Initial turn on Codex.",
    )
    sid = str(first["session_id"])
    first_turn_id = str(first["turn_id"])
    store.update_turn(sid, first_turn_id, status="completed")
    store.release_active_turn(sid, first_turn_id, last_error_code="usage_limit_exceeded")
    store.append_message(sid, role="user", text="Initial turn on Codex.", turn_id=first_turn_id)
    store.append_message(sid, role="agent", text="Initial Codex answer.", turn_id=first_turn_id)

    # Operator updates steward_executor on disk (e.g. via CLI) while binding JSON is still "codex".
    _configure_steward_executor(
        runtime_root,
        endpoint="antigravity",
        model="gemini-4-carbon-high",
        effort="high",
        policy="flexible",
        endpoint_models={
            "antigravity": {"model": "gemini-4-carbon-high", "reasoning_effort": "high"},
            "codex": {"model": "gpt-6.3-astra", "reasoning_effort": "high"},
        },
    )
    assert next(
        row for row in bindings.read()["bindings"] if row["binding_id"] == assistant_binding["binding_id"]
    )["executor_endpoint_id"] == "codex"

    # Next external request arrives before binding reconciliation: reuses same session_id and routes Turn to Antigravity!
    second = ext.admit(
        binding_id=str(assistant_binding["binding_id"]),
        source=assistant_source,
        request_ref="2" * 24,
        message="Second turn after Steward switched to Antigravity.",
    )
    assert second["session_id"] == sid
    claimed = store.claim_next_queued_turn(sid)
    assert claimed is not None and claimed["turn_id"] == second["turn_id"]

    loaded_sid = store.load_session(sid)
    assert loaded_sid is not None
    context = runtime.project_contexts.session_context(loaded_sid)
    runtime._ensure_adapter(loaded_sid, work_dir=context["project"], objective=context["objective"])

    migrated = store.load_session(sid)
    assert migrated is not None
    assert migrated["agent_id"] == "antigravity"
    assert migrated["executor_endpoint_id"] == "antigravity"
    assert migrated["agent_model_id"] == "gemini-4-carbon-high"
    assert migrated["last_error_code"] is None

    # Subsequent external turn while binding JSON is still "codex" continues to resolve the migrated session cleanly!
    store.update_turn(sid, str(second["turn_id"]), status="completed")
    store.release_active_turn(sid, str(second["turn_id"]), last_error_code=None)
    third = ext.admit(
        binding_id=str(assistant_binding["binding_id"]),
        source=assistant_source,
        request_ref="3" * 24,
        message="Third turn on migrated session before binding JSON publication.",
    )
    assert third["session_id"] == sid

    # Once queue clears, reconcile_steward_executors publishes "antigravity" + model into conversation-bindings.json.
    store.update_turn(sid, str(third["turn_id"]), status="interrupted")
    bindings.reconcile_steward_executors()
    published = next(
        row for row in bindings.read()["bindings"] if row["binding_id"] == assistant_binding["binding_id"]
    )
    assert published["executor_endpoint_id"] == "antigravity"
    assert published["executor_model"] == "gemini-4-carbon-high"
    assert len(starts) >= 2
    runtime.close()


def test_coupled_project_assistant_codex_quota_exhaustion_recovers_onto_antigravity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from loopx.capabilities.native_chat.codex_adapter import CodexAppServerAdapter

    runtime_root, store, runtime, _bindings, created_bindings, starts = _build_coupled_environment(
        tmp_path, monkeypatch
    )
    assistant_binding = created_bindings["assistant"]
    assistant_source = {
        "source_ref": "a" * 24,
        "sender_ref": assistant_binding["operator_ref"],
        "private_human_message": True,
    }
    ext = ChatExternalConversations.for_controller(runtime)
    monkeypatch.setattr(runtime, "resume_session_queue", lambda **_: None)

    req = ext.admit(
        binding_id=str(assistant_binding["binding_id"]),
        source=assistant_source,
        request_ref="4" * 24,
        message="Check pending project priorities.",
    )
    sid = str(req["session_id"])
    failed_turn_id = str(req["turn_id"])
    completed_at = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
    started_at = (datetime.now(timezone.utc) - timedelta(minutes=3)).isoformat()
    store.update_turn(
        sid,
        failed_turn_id,
        status="failed",
        upstream_turn_id="codex-upstream-turn-1",
        error_code="usage_limit_exceeded",
        error="Codex usage limit exceeded",
        started_at=started_at,
        first_event_at=started_at,
        completed_at=completed_at,
    )
    store.release_active_turn(sid, failed_turn_id, last_error_code="usage_limit_exceeded")
    ext.record_delivery("4" * 24, session_id=sid, turn_id=failed_turn_id, message_text="Quota failure notice")

    # Switch machine Steward executor to Antigravity so flexible pool offers Antigravity capacity.
    _configure_steward_executor(
        runtime_root,
        endpoint="antigravity",
        model="gemini-4-carbon-high",
        effort="high",
        policy="flexible",
        endpoint_models={
            "antigravity": {"model": "gemini-4-carbon-high", "reasoning_effort": "high"},
            "codex": {"model": "gpt-6.3-astra", "reasoning_effort": "high"},
        },
    )
    session_before = store.load_session(sid)
    assert session_before is not None
    monkeypatch.setattr(
        CodexAppServerAdapter,
        "failed_request_observation",
        staticmethod(
            lambda **_kw: {
                "thread_id": session_before["upstream_thread_id"],
                "turn_id": "codex-upstream-turn-1",
                "codex_error_info": "usageLimitExceeded",
                "only_original_user_item": True,
                "quota_available": False,
            }
        ),
    )

    recovered = ext.recover_failed_request(
        "4" * 24,
        source_observation=lambda _selected: {"message_id": "msg-4", "verified": True},
    )
    assert recovered["turn_id"] != failed_turn_id
    assert recovered["context_recovery"]["quota_attempt"] == 1
    assert recovered["context_recovery"]["quota_executor"] == "antigravity"

    claimed = store.claim_next_queued_turn(sid)
    assert claimed is not None and claimed["turn_id"] == recovered["turn_id"]
    loaded_sid = store.load_session(sid)
    assert loaded_sid is not None
    context = runtime.project_contexts.session_context(loaded_sid)
    runtime._ensure_adapter(loaded_sid, work_dir=context["project"], objective=context["objective"])

    after_recovery = store.load_session(sid)
    assert after_recovery is not None
    assert after_recovery["agent_id"] == "antigravity"
    assert after_recovery["executor_endpoint_id"] == "antigravity"
    assert after_recovery["agent_model_id"] == "gemini-4-carbon-high"
    assert after_recovery["last_error_code"] is None
    assert after_recovery["upstream_context_history"][-1]["thread_id"] == session_before["upstream_thread_id"]
    assert len(starts) >= 2
    runtime.close()


def test_lazy_topic_session_reconciliation_transitions_historical_topic_without_holding_or_forking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime_root, store, runtime, bindings, created_bindings, _starts = _build_coupled_environment(
        tmp_path, monkeypatch
    )
    steward_binding = created_bindings["steward"]
    root_source = {
        "source_ref": "1" * 24,
        "sender_ref": steward_binding["operator_ref"],
        "private_human_message": True,
    }
    topic_source = {
        "source_ref": "1" * 24,
        "topic_ref": "2" * 24,
        "sender_ref": steward_binding["operator_ref"],
        "private_human_message": True,
    }
    ext = ChatExternalConversations.for_controller(runtime)
    monkeypatch.setattr(runtime, "resume_session_queue", lambda **_: None)

    root_session, _ = runtime.open_session(
        goal_id=None,
        agent_id="codex",
        work_dir=Path("."),
        objective="",
        mode="resume_latest",
        conversation_binding_id=str(steward_binding["binding_id"]),
        source_context=root_source,
    )
    topic_session, _ = runtime.open_session(
        goal_id=None,
        agent_id="codex",
        work_dir=Path("."),
        objective="",
        mode="resume_latest",
        conversation_binding_id=str(steward_binding["binding_id"]),
        source_context=topic_source,
    )
    topic_sid = str(topic_session["session_id"])
    orig_topic_thread = str(topic_session["upstream_thread_id"])
    store.append_message(topic_sid, role="user", text="Earlier topic question.")
    store.append_message(topic_sid, role="agent", text="Earlier topic answer.")

    # Switch to Antigravity under preferred policy (not flexible) so binding reconciliation updates binding JSON.
    _configure_steward_executor(
        runtime_root,
        endpoint="antigravity",
        model="gemini-4-carbon-high",
        effort="high",
        policy="preferred",
    )
    runtime.reconcile_steward_coupled_executors()

    # Root session and binding reconciled immediately; dormant topic session stays untouched until inbound message.
    assert (store.load_session(str(root_session["session_id"])) or {})["agent_id"] == "antigravity"
    assert (store.load_session(topic_sid) or {})["agent_id"] == "codex"
    assert next(
        row for row in bindings.read()["bindings"] if row["binding_id"] == steward_binding["binding_id"]
    )["executor_endpoint_id"] == "antigravity"

    admitted = ext.admit(
        binding_id=str(steward_binding["binding_id"]),
        source=topic_source,
        request_ref="5" * 24,
        message="Follow-up inside historical topic thread.",
    )
    assert admitted["status"] == "accepted"
    assert admitted["session_id"] == topic_sid
    reconciled_topic = store.load_session(topic_sid)
    assert reconciled_topic is not None
    assert reconciled_topic["agent_id"] == "antigravity"
    assert reconciled_topic["executor_endpoint_id"] == "antigravity"
    assert reconciled_topic["agent_model_id"] == "gemini-4-carbon-high"
    assert reconciled_topic["upstream_context_history"][-1]["thread_id"] == orig_topic_thread
    assert [row["text"] for row in store.messages(topic_sid)] == [
        "Earlier topic question.",
        "Earlier topic answer.",
        "Follow-up inside historical topic thread.",
    ]
    runtime.close()
