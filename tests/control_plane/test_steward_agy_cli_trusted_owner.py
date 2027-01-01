"""Owner-scoped Steward admission for the Antigravity CLI OAR runtime."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
import threading
import urllib.request

import pytest

from loopx.capabilities.machine_configuration.builtins import build_builtin_machine_configuration_registry
from loopx.capabilities.machine_configuration.store import configure_machine_configuration
from loopx.chat.agent import CodexChatAgentError
from loopx.chat.endpoint_catalog import project_steward_endpoint_capabilities
from loopx.chat.manager import (
    MANAGER_AGENT_GOAL_ID, MANAGER_AGENT_OBJECTIVE, manager_executor_allocation, open_manager_session,
)
from loopx.chat.oar_chat_adapter import OarChatAdapter
from loopx.chat.runtime import ChatRuntimeController
from loopx.chat.server import ChatHTTPServer, ChatRequestHandler
from loopx.chat.store import ChatSessionStore
from test_managed_turn_oar_agy import _FakeOarClient, _install_fake_cli


def _apply_profile(root: Path, profile: str, *, model: str | None = None, effort: str | None = None) -> None:
    namespaces = {"manager_runtime": {"schema_version": "manager_runtime_profile_v0", "runtime_profile": profile}}
    if model is not None:
        namespaces["steward_executor"] = {
            "schema_version": "steward_executor_machine_defaults_v0", "executor_endpoint": "agy-cli",
            "executor_model": model, "executor_reasoning_effort": effort,
        }
    configuration = {"schema_version": "loopx_machine_configuration_v0", "namespaces": namespaces}
    registry = build_builtin_machine_configuration_registry()
    preview = configure_machine_configuration(
        runtime_root=root, configuration=configuration, registry=registry, execute=False)
    configure_machine_configuration(
        runtime_root=root, configuration=configuration, registry=registry,
        execute=True, expected_plan_revision=str(preview["plan_revision"]))


@pytest.fixture
def runtime(tmp_path: Path):
    controller = ChatRuntimeController(store=ChatSessionStore(tmp_path / "runtime"), codex_bin="missing-codex")
    try:
        yield controller
    finally:
        controller.close()


def _capabilities_http(runtime: ChatRuntimeController, tmp_path: Path) -> dict:
    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.verbose = False
    server.chat_store, server.runtime_controller = runtime.store, runtime
    server.lark_cli_resolution = SimpleNamespace(public_snapshot=lambda: {})
    server.selected_goal_id, server.scan_roots, server.limit = "", [], 20
    server.registry_path, server.runtime_root_override = tmp_path / "registry.json", None
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:{server.server_port}/api/chat/capabilities", timeout=10) as response:
            return json.load(response)
    finally:
        del server.runtime_controller  # The fixture owns and closes the controller.
        server.shutdown()
        server.server_close()
        worker.join(timeout=10)


def _agy_row(payload: dict) -> dict:
    return next(row for row in payload["adapters"] if row["agent_id"] == "agy-cli")


def test_trusted_owner_capabilities_model_catalog_and_complete_steward_turn(
    runtime: ChatRuntimeController, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _apply_profile(tmp_path / "runtime", "trusted_owner", model="gemini-4-neon", effort="high")
    _install_fake_cli(tmp_path, "agy", monkeypatch)
    payload = _capabilities_http(runtime, tmp_path)
    row = _agy_row(payload)
    assert payload["manager"]["runtime"]["runtime_profile"] == "trusted_owner"
    assert (row["available"], row["unavailable_reason"], row["steward_available"]) == (
        False, "oar_read_only_unavailable", True)
    assert manager_executor_allocation(
        runtime, "agy-cli", endpoint_capabilities=runtime.capabilities(),
    )["available"] is True
    support = {item["agent_id"]: item["trusted_owner_steward_supported"] for item in payload["adapters"]}
    assert {agent for agent, supported in support.items() if supported is True} == {
        "codex", "antigravity", "agy-cli",
    }
    assert support["claude-code"] is False

    client = _FakeOarClient(responses=["Steward answer complete."])
    client.probe_runtime = lambda runtime_id, **_: {
        "available": True, "models": {"kind": "ok", "models": [{
            "id": "gemini-4-neon", "displayName": "Gemini Neon", "default": True,
            "effortLevels": ["low", "medium", "high"]}]}}
    monkeypatch.setattr("loopx.chat.oar_chat_adapter.default_oar_client", lambda: client)
    models = runtime.inspect_agent_model_options("agy-cli", work_dir=tmp_path)
    assert models["agent_id"] == "agy-cli" and models["supported"] is True
    assert models["model"]["selected"] == "gemini-4-neon"
    assert models["model"]["options"][0]["reasoning_efforts"] == ["low", "medium", "high"]

    session, resumed = open_manager_session(
        controller=runtime, goal_id=MANAGER_AGENT_GOAL_ID, work_dir=tmp_path, mode="new")
    assert resumed is False and session["agent_id"] == "agy-cli"
    assert session["adapter_kind"] == "oar_runtime"
    assert client.opens[0]["runtimeId"] == "antigravity"
    assert client.opens[0]["permissionMode"] == "unrestricted_explicit"
    assert (client.opens[0]["model"], client.opens[0]["effort"]) == ("gemini-4-neon", "high")

    accepted, _ = runtime.submit_turn(
        session_id=session["session_id"], client_turn_id="steward-agy-turn-1",
        message="Report the completed state.", work_dir=tmp_path, objective=MANAGER_AGENT_OBJECTIVE)
    finished = runtime.wait_for_turn(
        session_id=session["session_id"], turn_id=accepted["turn_id"], timeout_sec=15)
    assert finished["status"] == "completed"
    messages = runtime.store.messages(session["session_id"])
    assert "Steward answer complete." in json.dumps(messages, ensure_ascii=False, default=str)
    assert client.prompts and "Report the completed state." in client.prompts[0]["input"]

    runtime.adapters.pop(session["session_id"]).close_session()
    restored = runtime._ensure_adapter(
        runtime.store.load_session(session["session_id"]), work_dir=tmp_path,
        objective=MANAGER_AGENT_OBJECTIVE)
    assert isinstance(restored, OarChatAdapter) and restored.permission_mode == "unrestricted_explicit"
    assert client.opens[1]["resume"] == session["upstream_thread_id"]


@pytest.mark.parametrize("stale", [None, {"model": "gemini-4-neon"}, {"effort": "high"},
                                   {"native_session_id": "different-thread"}, {"native_session_id": None}])
def test_machine_model_edit_resumes_only_a_confirmed_thread(
    runtime: ChatRuntimeController, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stale: dict | None,
) -> None:
    """Changing machine settings must not rotate a working Steward thread."""
    _apply_profile(tmp_path / "runtime", "trusted_owner", model="gemini-4-neon", effort="high")
    _install_fake_cli(tmp_path, "agy", monkeypatch)
    client = _FakeOarClient(responses=["Turn one answer.", "Turn two answer."])
    monkeypatch.setattr("loopx.chat.oar_chat_adapter.default_oar_client", lambda: client)

    session, resumed = open_manager_session(
        controller=runtime, goal_id=MANAGER_AGENT_GOAL_ID, work_dir=tmp_path, mode="new")
    assert resumed is False
    sid = session["session_id"]
    first_thread = session["upstream_thread_id"]
    assert client.opens[0].get("resume") is None
    assert (client.opens[0]["model"], client.opens[0]["effort"]) == ("gemini-4-neon", "high")

    accepted1, _ = runtime.submit_turn(
        session_id=sid, client_turn_id="steward-agy-turn-1",
        message="Report the completed state.", work_dir=tmp_path, objective=MANAGER_AGENT_OBJECTIVE)
    finished1 = runtime.wait_for_turn(session_id=sid, turn_id=accepted1["turn_id"], timeout_sec=15)
    assert finished1["status"] == "completed", finished1

    # The owner edits the machine steward defaults between Turns.
    _apply_profile(tmp_path / "runtime", "trusted_owner", model="gemini-4-aurora", effort="medium")

    if stale:
        original_open = client.open_session

        def unconfirmed(params):
            return {**original_open(params), **stale}

        monkeypatch.setattr(client, "open_session", unconfirmed)
        with pytest.raises(CodexChatAgentError, match="did not confirm") as caught:
            runtime._ensure_adapter(
                runtime.store.load_session(sid), work_dir=tmp_path, objective=MANAGER_AGENT_OBJECTIVE)
        assert caught.value.error_code == "unsupported_configuration"
        assert client.opens[1]["resume"] == first_thread
        assert (client.opens[1]["model"], client.opens[1]["effort"]) == ("gemini-4-aurora", "medium")
        saved = runtime.store.load_session(sid)
        assert saved["upstream_thread_id"] == first_thread
        assert saved["manager_executor_allocation"] == session["manager_executor_allocation"]
        assert (saved["agent_model_id"], saved["agent_reasoning_effort"]) == ("gemini-4-neon", "high")
        assert len(client.prompts) == 1
        return

    accepted2, _ = runtime.submit_turn(
        session_id=sid, client_turn_id="steward-agy-turn-2",
        message="Continue with the new model.", work_dir=tmp_path, objective=MANAGER_AGENT_OBJECTIVE)
    finished2 = runtime.wait_for_turn(session_id=sid, turn_id=accepted2["turn_id"], timeout_sec=15)
    assert finished2["status"] == "completed", finished2

    saved = runtime.store.load_session(sid)
    # Thread continuity: the second handshake resumes the exact same native
    # thread; no replacement/context-less thread was published.
    assert len(client.opens) == 2
    assert client.opens[1]["resume"] == first_thread
    assert saved["upstream_thread_id"] == first_thread
    assert not saved.get("upstream_context_history")
    # The new machine allocation and observed handshake both report Y/medium.
    assert (client.opens[1]["model"], client.opens[1]["effort"]) == (
        "gemini-4-aurora", "medium")
    assert saved["agent_model_id"] == "gemini-4-aurora"
    assert saved["agent_reasoning_effort"] == "medium"
    assert saved["manager_executor_allocation"]["model"] == "gemini-4-aurora"
    assert saved["manager_executor_allocation"]["reasoning_effort"] == "medium"
    # A new transport handle still addresses the original native thread.
    assert len(client.prompts) == 2
    second_key = str(client.prompts[1]["sessionKey"])
    assert client._native_ids[second_key] == first_thread
    assert "Continue with the new model." in client.prompts[1]["input"]
    assert "Turn one answer." not in client.prompts[1]["input"]


def test_restricted_capabilities_and_open_remain_fail_closed(
    runtime: ChatRuntimeController, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _apply_profile(tmp_path / "runtime", "restricted")
    _install_fake_cli(tmp_path, "agy", monkeypatch)
    payload = _capabilities_http(runtime, tmp_path)
    row = _agy_row(payload)
    assert payload["manager"]["runtime"]["runtime_profile"] == "restricted"
    assert (row["available"], row["unavailable_reason"], row["steward_available"]) == (
        False, "oar_read_only_unavailable", False)

    client = _FakeOarClient()
    monkeypatch.setattr("loopx.chat.oar_chat_adapter.default_oar_client", lambda: client)
    with pytest.raises(CodexChatAgentError, match="oar_read_only_unavailable") as caught:
        open_manager_session(
            controller=runtime, goal_id=MANAGER_AGENT_GOAL_ID, work_dir=tmp_path,
            executor_endpoint_id="agy-cli", mode="new")
    assert caught.value.error_code == "agent_endpoint_unavailable"
    assert not client.opens and not runtime.store.list_sessions()


def test_trusted_owner_requires_installed_agy_and_rejects_ordinary_goal(
    runtime: ChatRuntimeController, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _apply_profile(tmp_path / "runtime", "trusted_owner")
    empty = tmp_path / "empty-path"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    with pytest.raises(CodexChatAgentError, match="executable_not_found"):
        open_manager_session(
            controller=runtime, goal_id=MANAGER_AGENT_GOAL_ID, work_dir=tmp_path,
            executor_endpoint_id="agy-cli", mode="new")
    assert not runtime.store.list_sessions()

    _install_fake_cli(tmp_path, "agy", monkeypatch)
    original = runtime.capabilities
    monkeypatch.setattr(runtime, "capabilities", lambda: project_steward_endpoint_capabilities(
        original(), "trusted_owner"))
    with pytest.raises(CodexChatAgentError, match="oar_read_only_unavailable"):
        runtime.open_session(
            goal_id="ordinary-goal", agent_id="agy-cli", work_dir=tmp_path,
            objective="Ordinary Goal Chat", mode="new")
    assert not runtime.store.list_sessions()


def test_stale_steward_availability_cannot_grant_access_after_profile_change() -> None:
    raw = {"agent_id": "agy-cli", "source": "builtin_oar", "adapter_kind": "oar_runtime",
           "executable_installed": True, "available": False, "unavailable_reason": "oar_read_only_unavailable"}
    trusted, = project_steward_endpoint_capabilities([raw], "trusted_owner")
    assert trusted["steward_available"] is True and trusted["available"] is False
    restricted, = project_steward_endpoint_capabilities([trusted], "restricted")
    assert restricted["steward_available"] is False and restricted["available"] is False
    assert "steward_available" not in raw
