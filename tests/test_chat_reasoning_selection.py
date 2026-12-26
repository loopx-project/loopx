"""Advertised reasoning choices reach native Chat without rewriting old work."""
from contextlib import closing
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace

import pytest

from loopx.chat.acp import ACPStdioAdapter
from loopx.chat.agent import CodexChatAgentError
from loopx.chat.providers import codex_model_options
from loopx.chat.endpoints import AgentEndpointRegistry
from loopx.chat.runtime import ChatRuntimeController
from loopx.chat.store import ChatSessionStore
from test_chat_ordinary_project import ordinary  # noqa: F401


def test_codex_catalog_exposes_only_advertised_reasoning_levels(tmp_path, monkeypatch):
    binary = tmp_path / "codex"
    binary.touch()
    catalog = {"models": [{"slug": "fixture-model", "display_name": "Fixture",
        "base_instructions": "must not reach the browser",
        "supported_reasoning_levels": [{"effort": "low"}, {"effort": "high"},
                                       {"effort": "bad\nvalue"}, {"effort": 12}]},
        {"slug": "other-model"}]}
    monkeypatch.setattr(subprocess, "run", lambda *_args, **_kwargs:
                        SimpleNamespace(returncode=0, stdout=json.dumps(catalog)))
    result = codex_model_options(str(binary))
    assert result["selected"] == ""
    assert result["options"][0] == {"value": "fixture-model", "label": "Fixture",
                                    "reasoning_efforts": ["low", "high"]}
    assert "reasoning_efforts" not in result["options"][1]
    assert "must not reach" not in json.dumps(result)


ACP_CONFIG = r'''
import json, sys
from pathlib import Path
capture, behavior = Path(sys.argv[1]), sys.argv[2]
selected = {"model": "first", "depth": "low"}
def options():
    return [{"id": "model", "category": "model", "type": "select",
             "name": "Model", "currentValue": selected["model"],
             "options": [{"value": "first", "name": "First"}, {"value": "second", "name": "Second"}]},
            {"id": "depth", "category": "thought_level", "type": "select",
             "name": "Depth", "currentValue": selected["depth"],
             "options": [{"value": "low", "name": "Low"}, {"value": "high", "name": "High"}]}]
for line in sys.stdin:
    request = json.loads(line)
    with capture.open("a") as out: out.write(json.dumps(request)+"\n")
    method = request.get("method")
    if method == "initialize": result = {"protocolVersion": 1, "agentCapabilities": {"loadSession": True}}
    elif method == "session/new": result = {"sessionId": "fixture-session", "configOptions": options()}
    elif method == "session/load":
        # Recovery restores the provider's own configuration, not the request.
        selected.update({"model": "first", "depth": "low"})
        result = {"configOptions": options()}
    elif method == "session/set_config_option":
        if behavior != "ignore" or request["params"]["configId"] != "depth":
            selected[request["params"]["configId"]] = request["params"]["value"]
        result = {"configOptions": options()}
    elif method == "session/close": result = {}
    else: continue
    print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
'''


@pytest.mark.parametrize("behavior", ["apply", "ignore"])
def test_acp_reasoning_category_is_applied_and_verified_over_stdio(tmp_path: Path, behavior):
    script, capture = tmp_path / "agent.py", tmp_path / "capture.jsonl"
    script.write_text(ACP_CONFIG)
    kwargs = dict(command=(sys.executable, str(script), str(capture), behavior),
                  work_dir=tmp_path, config_values={"model": "second", "reasoning_effort": "high"})
    if behavior == "ignore":
        with pytest.raises(CodexChatAgentError) as error:
            ACPStdioAdapter.start(**kwargs)
        assert error.value.error_code == "unsupported_configuration"
    else:
        adapter = ACPStdioAdapter.start(**kwargs)
        try:
            assert adapter.reasoning_options()["selected"] == "high"
            assert adapter.model_settings["agent_reasoning_effort"] == "high"
        finally:
            adapter.close_session()
        calls = [json.loads(line) for line in capture.read_text().splitlines()]
        sets = [row["params"] for row in calls if row["method"] == "session/set_config_option"]
        assert [(row["configId"], row["value"]) for row in sets] == [("model", "second"), ("depth", "high")]


def test_http_reasoning_selection_reaches_real_native_turn_and_restart(ordinary):  # noqa: F811
    store, runtime, contexts, request, capture, _fake, _workspace = ordinary
    body = {"context_kind": "project", "project_ref": contexts.available()[0]["project_ref"],
            "agent_reasoning_effort": "high"}
    code, opened = request("/api/chat/sessions", body)
    assert code == 201, opened
    sid = opened["session_id"]
    assert opened["session"]["agent_reasoning_effort"] == "high"
    for ingress in ["first", "after-restart"]:
        code, turn = request(f"/api/chat/sessions/{sid}/turns", {"client_turn_id": ingress, "message": "Inspect."})
        assert code == 202, turn
        assert runtime.wait_for_turn(session_id=sid, turn_id=turn["turn_id"], timeout_sec=10)["status"] == "completed"
        if ingress == "first":
            runtime.adapters.pop(sid).close_session()
            code, resumed = request("/api/chat/sessions", body)
            assert code == 200 and resumed["session_id"] == sid
    packets = [json.loads(line) for line in capture.read_text().splitlines()]
    starts = [row["params"] for row in packets if row["method"] == "thread/start"]
    resumes = [row["params"] for row in packets if row["method"] == "thread/resume"]
    turns = [row["params"] for row in packets if row["method"] == "turn/start"]
    assert len(starts) == len(resumes) == 1 and len(turns) == 2
    assert starts[0]["config"]["model_reasoning_effort"] == "high"
    assert resumes[0]["config"]["model_reasoning_effort"] == "high"
    assert all(row["effort"] == "high" for row in turns)
    assert len(store.list_sessions()) == 1


@pytest.mark.parametrize("value", [12, True, "", "bad\nvalue", [], "x" * 161])
def test_http_rejects_invalid_reasoning_before_opening_session(ordinary, value):  # noqa: F811
    store, _runtime, contexts, request, capture, _fake, _workspace = ordinary
    code, failed = request("/api/chat/sessions", {"context_kind": "project",
        "project_ref": contexts.available()[0]["project_ref"], "agent_reasoning_effort": value})
    assert code == 400 and "agent_reasoning_effort" in failed["error"]
    assert not store.list_sessions() and not capture.exists()


def test_http_missing_native_effort_readback_is_not_reported_as_applied(ordinary):  # noqa: F811
    store, _runtime, contexts, request, _capture, fake, _workspace = ordinary
    source = fake.read_text()
    expected = '"reasoningEffort": request["params"].get("config", {}).get("model_reasoning_effort", "xhigh")'
    assert expected in source
    fake.write_text(source.replace(expected, '"reasoningEffort": None'))
    code, failed = request("/api/chat/sessions", {"context_kind": "project",
        "project_ref": contexts.available()[0]["project_ref"], "agent_reasoning_effort": "high"})
    assert code == 424 and failed["error_code"] == "unsupported_configuration"
    assert not store.list_sessions()


def test_explicit_new_settings_preserve_the_original_running_conversation(ordinary):  # noqa: F811
    store, runtime, contexts, request, _capture, _fake, _workspace = ordinary
    body = {"context_kind": "project", "project_ref": contexts.available()[0]["project_ref"],
            "agent_reasoning_effort": "high"}
    first = request("/api/chat/sessions", body)[1]["session_id"]
    turn = request(f"/api/chat/sessions/{first}/turns", {"client_turn_id": "working", "message": "wait for steer"})[1]
    before = store.load_session(first)
    code, refused = request("/api/chat/sessions", {**body, "mode": "resume_latest",
        "agent_model_id": "other-model", "agent_reasoning_effort": "low"})
    assert code == 424 and refused["error_code"] == "unsupported_configuration"
    assert len(store.list_sessions()) == 1
    code, selected = request("/api/chat/sessions", {**body, "mode": "new", "agent_reasoning_effort": "low"})
    assert code == 201 and selected["session_id"] != first
    assert selected["session"]["agent_reasoning_effort"] == "low"
    retained = store.load_session(first)
    assert retained["active_turn_id"] == before["active_turn_id"] == turn["turn_id"]
    assert retained["upstream_thread_id"] == before["upstream_thread_id"]
    assert retained["agent_reasoning_effort"] == "high"
    assert store.load_turn(first, turn["turn_id"])["status"] in {"starting", "running"}
    runtime.steer_active_turn(session_id=first, expected_turn_id=turn["turn_id"],
                              client_ingress_id="release-fixture", message="Finish.")
    assert runtime.wait_for_turn(session_id=first, turn_id=turn["turn_id"], timeout_sec=10)["status"] == "completed"
    assert not store.messages(selected["session_id"])


@pytest.mark.parametrize("agent_id", ["fixture-acp", "opencode"])
def test_registered_acp_discovery_and_selection_share_native_configuration(tmp_path, monkeypatch, agent_id):
    capture = tmp_path / "capture.jsonl"
    if agent_id == "opencode":
        monkeypatch.setenv("LOOPX_EXECUTION_ENGINE", "oar")
        binary = tmp_path / ("opencode.cmd" if sys.platform == "win32" else "opencode")
        if sys.platform == "win32":
            binary.write_text(f'@"{sys.executable}" %*\n')
        else:
            binary.symlink_to(sys.executable)
        (tmp_path / "acp").write_text(
            f"import sys\nsys.argv[1:] = [{str(capture)!r}, 'apply']\n" + ACP_CONFIG
        )
        command = [str(binary), "acp"]
    else:
        script = tmp_path / "agent.py"
        script.write_text(ACP_CONFIG)
        command = [sys.executable, str(script), str(capture), "apply"]
    store = ChatSessionStore(tmp_path / "runtime")
    endpoints = AgentEndpointRegistry(store.root)
    endpoints.upsert({"agent_id": agent_id, "display_name": "Fixture ACP", "location": "local",
                      "command": command})
    runtime = ChatRuntimeController(store=store, codex_bin="unavailable-fixture-codex", endpoint_registry=endpoints)
    with closing(runtime):
        discovery = runtime.inspect_agent_model_options(agent_id, work_dir=tmp_path, agent_model_id="second")
        assert discovery["model"]["selected"] == "second"
        assert discovery["reasoning_effort"]["id"] == "depth"
        assert not store.list_sessions(), "Discovery must not publish a conversation or run a prompt"
        session, _ = runtime.open_session(goal_id="fixture", agent_id=agent_id, work_dir=tmp_path,
            objective="Inspect.", mode="new", agent_model_id="second", agent_reasoning_effort="high")
        assert store.public_session(session)["agent_reasoning_effort"] == "high"
        assert store.public_session(session)["agent_model_id"] == "second"
        assert not store.messages(session["session_id"])
        packets = [json.loads(line) for line in capture.read_text().splitlines()]
        assert not any(row["method"] == "session/prompt" for row in packets)


def test_acp_restart_records_provider_restored_settings_instead_of_failing(tmp_path):
    """Recovery reports the provider's configuration; that is not a failed request."""
    script, capture = tmp_path / "agent.py", tmp_path / "capture.jsonl"
    script.write_text(ACP_CONFIG)
    store = ChatSessionStore(tmp_path / "runtime")
    endpoints = AgentEndpointRegistry(store.root)
    endpoints.upsert({"agent_id": "fixture-acp", "display_name": "Fixture ACP", "location": "local",
                      "command": [sys.executable, str(script), str(capture), "apply"]})
    first = ChatRuntimeController(store=store, codex_bin="unavailable-fixture-codex",
                                  endpoint_registry=endpoints)
    with closing(first):
        session, was_resumed = first.open_session(
            goal_id="fixture-restart", agent_id="fixture-acp", work_dir=tmp_path,
            objective="Resume after a Chat restart.", mode="new",
            agent_model_id="second", agent_reasoning_effort="high")
        assert was_resumed is False
        assert session["agent_model_id"] == "second"
        assert session["requested_agent_model_id"] == "second"
        assert session["agent_reasoning_effort"] == "high"

    second = ChatRuntimeController(store=store, codex_bin="unavailable-fixture-codex",
                                   endpoint_registry=endpoints)
    with closing(second):
        restored, was_resumed = second.open_session(
            goal_id="fixture-restart", agent_id="fixture-acp", work_dir=tmp_path,
            objective="Resume after a Chat restart.", mode="resume_latest")
        assert was_resumed is True
        assert restored["session_id"] == session["session_id"]
        # The ACP provider restores its own values.  Record that readback instead
        # of rejecting a valid recovery for not echoing the original request.
        assert restored["agent_model_id"] == "first"
        assert restored["agent_reasoning_effort"] == "low"
        assert restored["requested_agent_model_id"] == "second"
        assert any(json.loads(line)["method"] == "session/load"
                   for line in capture.read_text().splitlines())


def test_codex_catalog_failure_is_retryable_without_inventing_current_model(tmp_path, monkeypatch):
    runtime = ChatRuntimeController(store=ChatSessionStore(tmp_path / "runtime"), codex_bin="fixture")
    monkeypatch.setattr(runtime, "capabilities", lambda: [{"agent_id": "codex", "available": True}])
    monkeypatch.setattr("loopx.chat.providers.codex_model_options", lambda *_args, **_kwargs: None)
    with closing(runtime):
        with pytest.raises(CodexChatAgentError) as error:
            runtime.inspect_agent_model_options("codex", work_dir=tmp_path)
        assert error.value.error_code == "provider_unavailable"
        assert "account" in str(error.value) and "retry" in str(error.value)
        assert not runtime.store.list_sessions()


@pytest.mark.parametrize("field", ["requested_agent_model_id", "requested_agent_reasoning_effort", "agent_reasoning_effort"])
def test_invalid_model_settings_create_no_partial_session_directory(tmp_path, field):
    store = ChatSessionStore(tmp_path / "runtime")
    with pytest.raises(ValueError):
        store.create_session(goal_id="fixture", agent_id="codex", adapter_kind="codex_app_server",
                             upstream_thread_id="fixture-thread", **{field: "invalid\nvalue"})
    assert not list(store.sessions_root.iterdir())


def test_absent_requested_settings_remain_distinct_from_explicit_inheritance(tmp_path):
    store = ChatSessionStore(tmp_path / "runtime")
    args = dict(goal_id="fixture", agent_id="codex", adapter_kind="codex_app_server", upstream_thread_id="fixture")
    legacy = store.create_session(**args)
    explicit = store.create_session(**args, requested_agent_model_id=None, requested_agent_reasoning_effort=None)
    assert "requested_agent_model_id" not in legacy and "requested_agent_reasoning_effort" not in legacy
    assert explicit["requested_agent_model_id"] is None and explicit["requested_agent_reasoning_effort"] is None
    assert legacy["agent_model_id"] is None and legacy["agent_reasoning_effort"] is None


@pytest.mark.parametrize("field", ["agent_model_id", "agent_reasoning_effort"])
def test_unsupported_executor_settings_fail_before_native_start(tmp_path, monkeypatch, field):
    store = ChatSessionStore(tmp_path / "runtime")
    runtime = ChatRuntimeController(store=store, codex_bin="unavailable-fixture-codex")
    monkeypatch.setattr(runtime, "capabilities", lambda: [{"agent_id": "fixture-direct", "adapter_kind": "direct", "available": True}])
    monkeypatch.setattr(runtime, "_start_adapter", lambda **_kwargs: pytest.fail("Unsupported setting must fail before starting a host"))
    with closing(runtime):
        with pytest.raises(CodexChatAgentError) as error:
            runtime.open_session(goal_id="fixture", agent_id="fixture-direct", work_dir=tmp_path,
                                 objective="Inspect.", mode="new", **{field: "high"})
        assert error.value.error_code == "unsupported_configuration"
        assert not store.list_sessions()


def test_setting_validation_preserves_the_real_endpoint_readiness_error(tmp_path, monkeypatch):
    runtime = ChatRuntimeController(store=ChatSessionStore(tmp_path / "runtime"), codex_bin="unavailable-fixture-codex")
    monkeypatch.setattr(runtime, "capabilities", lambda: [{"agent_id": "fixture-direct", "adapter_kind": "direct",
                                                         "available": False, "unavailable_reason": "api_key_not_set"}])
    with closing(runtime):
        with pytest.raises(CodexChatAgentError) as error:
            runtime.open_session(goal_id="fixture", agent_id="fixture-direct", work_dir=tmp_path,
                objective="Inspect.", mode="new", agent_model_id="fixture-model", agent_reasoning_effort="high")
        assert error.value.error_code == "agent_endpoint_unavailable"
        assert "api_key_not_set" in str(error.value)
        assert not runtime.store.list_sessions()


def test_managed_catalog_separates_host_support_from_chat_readiness(tmp_path, monkeypatch):
    catalog = [
        {"agent_id": "codex", "available": False},
        {"agent_id": "antigravity", "available": True},
        {"agent_id": "claude-code", "available": True, "managed_unrestricted_available": True},
        {"agent_id": "agy-cli", "source": "builtin_oar", "available": False, "managed_unrestricted_available": True},
        {"agent_id": "pi", "source": "builtin_oar", "available": False, "managed_unrestricted_available": True},
    ]
    monkeypatch.setattr("loopx.chat.runtime.builtin_chat_endpoints", lambda **_: catalog)
    shadow = SimpleNamespace(agent_id="pi", public_summary=lambda: {"agent_id": "pi", "available": True})
    with closing(ChatRuntimeController(store=ChatSessionStore(tmp_path / "runtime"), codex_bin="missing")) as controller:
        monkeypatch.setattr(controller.endpoint_registry, "list", lambda: [shadow])
        rows = controller.capabilities()
        assert len(rows) == 5
        endpoints = {row["agent_id"]: row for row in rows}
        assert endpoints["codex"]["managed_session_supported"] and not endpoints["codex"]["available"]
        assert endpoints["agy-cli"]["managed_session_supported"] and not endpoints["agy-cli"]["available"]
        assert endpoints["claude-code"]["available"] and endpoints["claude-code"]["managed_session_supported"]
        assert endpoints["antigravity"]["available"] and not endpoints["antigravity"]["managed_session_supported"]
        assert endpoints["pi"]["available"] and not endpoints["pi"]["managed_session_supported"]
        assert "managed_unrestricted_available" not in endpoints["pi"]
        assert [row["agent_id"] for row in rows if row.get("managed_subscription_supported")] == ["codex"]
        assert not controller.store.list_sessions()


def test_core_chat_refuses_installed_oar_endpoint_without_read_only_support(tmp_path, monkeypatch):
    import os

    binary = tmp_path / ("grok.exe" if sys.platform == "win32" else "grok")
    binary.touch(mode=0o700)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ.get("PATH", ""))
    with closing(ChatRuntimeController(store=ChatSessionStore(tmp_path / "runtime"), codex_bin="missing-codex")) as controller:
        row = next(row for row in controller.capabilities() if row["agent_id"] == "grok")
        assert row["available"] is False
        assert row["unavailable_reason"] == "oar_read_only_unavailable"
        monkeypatch.setattr(controller, "_start_adapter", lambda **_: pytest.fail("opened an unavailable endpoint"))
        with pytest.raises(CodexChatAgentError, match=row["unavailable_reason"]) as discovery:
            controller.inspect_agent_model_options("grok", work_dir=tmp_path)
        with pytest.raises(CodexChatAgentError, match=row["unavailable_reason"]) as admission:
            controller.open_session(agent_id="grok", goal_id="fixture", mode="new", work_dir=tmp_path, objective="")
        assert discovery.value.error_code == admission.value.error_code == "agent_endpoint_unavailable"
        assert not controller.store.list_sessions()


def test_oar_grok_form_uses_local_catalog_and_confirms_first_session(tmp_path, monkeypatch):
    from loopx.chat.oar_chat_adapter import OarChatAdapter

    returned_model = "native-model"
    listing = {"kind": "ok", "models": [
        {"id": returned_model, "displayName": "Native model", "effortLevels": ["low", "high"], "default": True},
        {"id": "retired", "disabled": {"reason": "Unavailable"}},
    ]}
    probes = []

    def probe(runtime_id, **options):
        probes.append((runtime_id, options))
        return {"available": True, "models": listing}

    store = ChatSessionStore(tmp_path / "runtime")
    with closing(ChatRuntimeController(store=store, codex_bin="codex")) as controller:
        monkeypatch.setattr(controller, "capabilities", lambda: [
            {"agent_id": "grok", "adapter_kind": "oar_runtime", "oar_runtime_id": "grok", "available": True}])
        monkeypatch.setattr("loopx.chat.oar_chat_adapter.default_oar_client",
                            lambda: SimpleNamespace(probe_runtime=probe))
        catalog = controller.inspect_agent_model_options("grok", work_dir=tmp_path)
        assert probes == [("grok", {"cwd": str(tmp_path), "include_models": True})]
        assert catalog["oar_runtime_id"] == "grok" and catalog["model"]["options"] == [
            {"value": returned_model, "label": "Native model", "reasoning_efforts": ["low", "high"]}]
        assert not store.list_sessions()
        from loopx.chat.oar_chat_adapter import clear_oar_model_options_cache
        clear_oar_model_options_cache()
        listing.update(kind="unauthenticated")
        with pytest.raises(CodexChatAgentError, match="Sign in"):
            controller.inspect_agent_model_options("grok", work_dir=tmp_path)
        listing.update(kind="ok", models=[])
        assert not controller.inspect_agent_model_options("grok", work_dir=tmp_path)["supported"]

        adapter = OarChatAdapter("grok", "Grok", tmp_path, "native-session",
                                 resolved_model=returned_model, resolved_reasoning_effort="high")
        monkeypatch.setattr(controller, "_start_adapter", lambda **kwargs: adapter)
        opened, _ = controller.open_session(goal_id="test-goal", agent_id="grok", mode="new", work_dir=tmp_path,
                                            objective="", agent_model_id=returned_model, agent_reasoning_effort="high")
        assert store.public_session(opened)["agent_model_id"] == returned_model
        assert store.public_session(opened)["agent_reasoning_effort"] == "high"
        with pytest.raises(CodexChatAgentError, match="did not confirm"):
            controller.open_session(goal_id="test-goal", agent_id="grok", mode="new", work_dir=tmp_path,
                                    objective="", agent_model_id="different")
        assert len(store.list_sessions()) == 1


def test_oar_chat_model_options_cache_singleflight_and_non_error_policy(tmp_path, monkeypatch):
    import threading
    import time
    from loopx.chat import oar_chat_adapter as adapter

    adapter.clear_oar_model_options_cache()
    real_monotonic = time.monotonic
    real_sleep = time.sleep
    now = [100.0]
    monkeypatch.setattr(adapter.time, "monotonic", lambda: now[0])
    calls = []
    started = threading.Event()
    release = threading.Event()
    mode = {"kind": "ok", "model": "model-a"}

    def probe(runtime_id, **options):
        calls.append((runtime_id, options, mode["kind"], mode["model"]))
        if mode["kind"] == "slow":
            started.set()
            assert release.wait(timeout=5)
            return {
                "available": True,
                "models": {"kind": "ok", "models": [
                    {"id": mode["model"], "displayName": "Model Slow", "effortLevels": ["high"], "default": True},
                ]},
            }
        if mode["kind"] == "unavailable":
            return {"available": False}
        if mode["kind"] == "unauthenticated":
            return {"available": True, "models": {"kind": "unauthenticated"}}
        if mode["kind"] == "empty":
            return {"available": True, "models": {"kind": "ok", "models": []}}
        if mode["kind"] == "error":
            raise adapter.OarHostError("probe_failed", "boom")
        return {
            "available": True,
            "models": {"kind": "ok", "models": [
                {"id": mode["model"], "displayName": "Model " + mode["model"], "effortLevels": ["low", "high"], "default": True},
            ]},
        }

    monkeypatch.setattr(adapter, "default_oar_client", lambda: SimpleNamespace(probe_runtime=probe))
    try:
        # 1. Successful catalog caches and returns isolated copies.
        first = adapter.oar_chat_model_options(tmp_path, agent_id="agy-cli", runtime_id="antigravity", display_name="Antigravity CLI")
        assert len(calls) == 1
        first["model"]["options"][0]["label"] = "MUTATED"
        second = adapter.oar_chat_model_options(tmp_path, agent_id="agy-cli", runtime_id="antigravity", display_name="Antigravity CLI")
        assert len(calls) == 1
        assert second["model"]["options"][0]["label"] == "Model model-a"

        # 2. force_refresh bypasses and updates cache.
        mode["model"] = "model-b"
        refreshed = adapter.oar_chat_model_options(
            tmp_path, agent_id="agy-cli", runtime_id="antigravity", display_name="Antigravity CLI", force_refresh=True,
        )
        assert len(calls) == 2
        assert refreshed["model"]["selected"] == "model-b"
        cached_after = adapter.oar_chat_model_options(
            tmp_path, agent_id="agy-cli", runtime_id="antigravity", display_name="Antigravity CLI",
        )
        assert len(calls) == 2
        assert cached_after["model"]["selected"] == "model-b"

        # 3. TTL expiration triggers a new probe.
        now[0] += adapter._OAR_MODEL_OPTIONS_CACHE_TTL_SECONDS + 1.0
        mode["model"] = "model-c"
        expired = adapter.oar_chat_model_options(
            tmp_path, agent_id="agy-cli", runtime_id="antigravity", display_name="Antigravity CLI",
        )
        assert len(calls) == 3
        assert expired["model"]["selected"] == "model-c"

        # 4. Concurrent callers coalesce into one probe_runtime call.
        adapter.clear_oar_model_options_cache()
        mode.update(kind="slow", model="model-shared")
        results: list[dict] = []
        errors: list[BaseException] = []

        def run_call():
            try:
                results.append(adapter.oar_chat_model_options(
                    tmp_path, agent_id="agy-cli", runtime_id="antigravity", display_name="Antigravity CLI",
                ))
            except BaseException as exc:  # pragma: no cover - test assertion
                errors.append(exc)

        t1 = threading.Thread(target=run_call)
        t2 = threading.Thread(target=run_call)
        t1.start()
        assert started.wait(timeout=5)
        t2.start()
        # Give t2 a moment to join the in-flight entry before releasing probe.
        deadline = real_monotonic() + 2.0
        while real_monotonic() < deadline:
            with adapter._oar_model_options_lock:
                if adapter._oar_model_options_inflight:
                    break
            real_sleep(0.01)
        real_sleep(0.05)
        release.set()
        t1.join(timeout=5)
        t2.join(timeout=5)
        assert not errors
        assert len(results) == 2
        assert len(calls) == 4
        assert results[0]["model"]["selected"] == "model-shared"
        assert results[1]["model"]["selected"] == "model-shared"
        assert results[0] is not results[1]

        # 5. Errors, unauthenticated, unavailable, and empty catalogs are NEVER cached.
        adapter.clear_oar_model_options_cache()
        for kind in ("error", "unavailable", "unauthenticated", "empty"):
            mode["kind"] = kind
            if kind == "empty":
                res = adapter.oar_chat_model_options(
                    tmp_path, agent_id="agy-cli", runtime_id="antigravity", display_name="Antigravity CLI",
                )
                assert res["supported"] is False
            else:
                with pytest.raises(CodexChatAgentError):
                    adapter.oar_chat_model_options(
                        tmp_path, agent_id="agy-cli", runtime_id="antigravity", display_name="Antigravity CLI",
                    )
        mode.update(kind="ok", model="model-recovered")
        recovered = adapter.oar_chat_model_options(
            tmp_path, agent_id="agy-cli", runtime_id="antigravity", display_name="Antigravity CLI",
        )
        assert recovered["model"]["selected"] == "model-recovered"
        assert len(calls) == 9
    finally:
        release.set()
        adapter.clear_oar_model_options_cache()


def test_agent_model_options_http_force_refresh_validation(tmp_path):
    import http.client
    import json
    import threading
    import loopx.chat.server as chat_server

    store = ChatSessionStore(tmp_path / "runtime")
    calls = []

    def inspect_options(agent_id, *, work_dir, force_refresh=False):
        calls.append((agent_id, work_dir, force_refresh))
        return {"agent_id": agent_id, "supported": True, "model": {"options": []}}

    server = chat_server.ChatHTTPServer(("127.0.0.1", 0), chat_server.ChatRequestHandler)
    server.verbose = False
    server.chat_store = store
    server.runtime_controller = SimpleNamespace(close=lambda: None, inspect_agent_model_options=inspect_options)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        def post(payload):
            conn = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
            try:
                conn.request(
                    "POST", "/api/chat/agent-model-options",
                    body=json.dumps(payload),
                    headers={"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{server.server_port}"},
                )
                resp = conn.getresponse()
                return resp.status, json.loads(resp.read())
            finally:
                conn.close()

        status, body = post({"agent_id": "agy-cli", "force_refresh": "yes"})
        assert status == 400 and "force_refresh" in body["error"]
        assert calls == []

        status, body = post({"agent_id": "agy-cli", "force_refresh": True})
        assert status == 200 and body["ok"] is True
        assert len(calls) == 1 and calls[0][2] is True

        status, body = post({"agent_id": "agy-cli"})
        assert status == 200 and body["ok"] is True
        assert len(calls) == 2 and calls[1][2] is False
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
