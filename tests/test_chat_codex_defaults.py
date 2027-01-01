"""Configured Goal Chat defaults use native settings without retargeting work."""
from contextlib import closing
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from loopx.capabilities.machine_configuration.builtins import build_builtin_machine_configuration_registry
from loopx.capabilities.configuration_ui import capability_configuration_editor
from loopx.capabilities.machine_configuration.store import configure_machine_configuration, read_machine_configuration
from loopx.capabilities.native_chat.machine_defaults import (
    CODEX_CHAT_DEFAULTS_SCHEMA_VERSION,
    codex_profile_home,
    codex_profile_options,
    normalize_codex_chat_defaults,
)
from loopx.chat.runtime import ChatRuntimeController, CodexAppServerAdapter
from loopx.chat.store import ChatSessionStore


def configure(root, **fields):
    kwargs = dict(runtime_root=root, configuration={"schema_version": "loopx_machine_configuration_v0",
        "namespaces": {"codex_chat": {"schema_version": CODEX_CHAT_DEFAULTS_SCHEMA_VERSION, **fields}}},
        registry=build_builtin_machine_configuration_registry())
    preview = configure_machine_configuration(**kwargs)
    return configure_machine_configuration(**kwargs, execute=True, expected_plan_revision=preview["plan_revision"])


@pytest.mark.parametrize("selection", ["configured", "sibling", "explicit"])
def test_saved_profile_alias_opens_ordinary_conversation(tmp_path, monkeypatch, request, selection):
    """Physical scan dedup must preserve every supported profile's logical name.

    Run the real configuration transaction, editor and conversation path. Only
    the final native adapter launch is replaced; no model or live store is used.
    """
    home = tmp_path / ".codex"
    home.mkdir()
    native_config = 'model = "fixture-model"\n'
    (home / "config.toml").write_text(native_config, encoding="utf-8")
    alias = tmp_path / ".codex-alias"
    if os.name == "nt":
        created = subprocess.run(
            ["cmd.exe", "/d", "/c", "mklink", "/J", str(alias), str(home)],
            capture_output=True,
        )
        assert created.returncode == 0, created.stderr or created.stdout
        request.addfinalizer(alias.rmdir)
    else:
        alias.symlink_to(home, target_is_directory=True)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setenv("LOOPX_CHAT_CODEX_HOME", str(home))
    monkeypatch.delenv("CODEX_HOME", raising=False)
    monkeypatch.delenv("LOOPX_CODEX_HOMES", raising=False)
    if selection == "configured":
        monkeypatch.setenv("CODEX_HOME", str(alias))
    elif selection == "explicit":
        monkeypatch.setenv("LOOPX_CODEX_HOMES", os.pathsep.join(map(str, [alias, home])))
    profile = "codex-alias" if selection == "sibling" else "codex"
    root = tmp_path / "runtime"
    assert configure(root, codex_profile=profile)["status"] == "applied"
    stored = read_machine_configuration(root, registry=build_builtin_machine_configuration_registry())
    defaults = stored["namespaces"]["codex_chat"]
    assert defaults["codex_profile"] == profile
    calls = []

    def start(**kwargs):
        calls.append(kwargs)
        return CodexAppServerAdapter(SimpleNamespace(
            model="fixture-model", resolved_model="fixture-model", resolved_reasoning_effort=None,
            service_tier=None, read_only_review=False, thread_id="fixture-native-thread",
            process=SimpleNamespace(poll=lambda: None), close=lambda: None,
        ))

    monkeypatch.setattr(CodexAppServerAdapter, "start", start)
    # An existing executable satisfies the real readiness probe without running it.
    runtime = ChatRuntimeController(store=ChatSessionStore(root), codex_bin=sys.executable)
    with closing(runtime):
        session, reused = runtime.open_session(
            goal_id="fixture", agent_id="codex", work_dir=tmp_path, objective="Inspect.", mode="new",
        )
        assert not reused
        assert codex_profile_options() == ["codex", "codex-alias"]
        editor = capability_configuration_editor("codex_chat")
        assert next(field for field in editor["fields"] if field["key"] == "codex_profile")["options"] == [
            "codex", "codex-alias",
        ]
        assert codex_profile_home(home, defaults) == home.resolve()
        assert session["codex_home"] == str(home.resolve())
        assert session["codex_chat_configuration"]["codex_profile"] == profile
        assert session["upstream_thread_id"] == "fixture-native-thread"
        assert len(calls) == 1 and calls[0]["codex_home"] == home.resolve()
        assert runtime.store.load_session(session["session_id"])["codex_home"] == str(home.resolve())
        assert (home / "config.toml").read_text(encoding="utf-8") == native_config
        assert read_machine_configuration(root, registry=build_builtin_machine_configuration_registry()) == stored


def runtime_fixture(tmp_path, monkeypatch, *, registry_path=None):
    base, gpt = tmp_path / ".codex-ds", tmp_path / ".codex-gpt"
    base.mkdir()
    gpt.mkdir()
    (gpt / "config.toml").write_text('model = "gpt-6.1-sol"\nmodel_reasoning_effort = "max"\n')
    monkeypatch.setenv("LOOPX_CHAT_CODEX_HOME", str(base))
    monkeypatch.setenv("LOOPX_CODEX_HOMES", str(gpt))
    root = tmp_path / "runtime"
    runtime = ChatRuntimeController(store=ChatSessionStore(root), registry_path=registry_path, codex_bin="fixture")
    monkeypatch.setattr(runtime, "capabilities", lambda: [
        {"agent_id": "codex", "available": True, "adapter_kind": "codex_app_server"},
    ])
    calls = []

    def start(**kwargs):
        calls.append(kwargs)
        settings = kwargs.get("agent_config") or {}
        return CodexAppServerAdapter(SimpleNamespace(model=settings.get("model") or "inherited-model",
            resolved_model=settings.get("model") or "inherited-model",
            resolved_reasoning_effort=settings.get("reasoning_effort"), service_tier=settings.get("service_tier"),
            read_only_review=False,
            thread_id=f"native-{len(calls)}", process=SimpleNamespace(poll=lambda: None), close=lambda: None))

    monkeypatch.setattr(runtime, "_start_adapter", start)
    return runtime, root, base, gpt, calls


def test_model_effort_and_speed_are_separate_and_reversible_defaults(tmp_path, monkeypatch):
    runtime, root, base, gpt, calls = runtime_fixture(tmp_path, monkeypatch)
    open_args = dict(goal_id="fixture", agent_id="codex", work_dir=tmp_path, objective="Inspect.")
    with closing(runtime):
        old, _ = runtime.open_session(**open_args, mode="new")
        configure(root, codex_profile="codex-gpt", model="gpt-6.1-sol", reasoning_effort="high", service_tier="fast")
        selected, reused = runtime.open_session(**open_args, mode="resume_latest")
        assert not reused and selected["session_id"] != old["session_id"]
        assert selected["codex_home"] == str(gpt)
        assert calls[-1]["codex_home_override"] == gpt
        assert {key: calls[-1]["agent_config"][key] for key in ("model", "reasoning_effort", "service_tier")} == {
            "model": "gpt-6.1-sol", "reasoning_effort": "high", "service_tier": "fast"}
        public = runtime.store.public_session(selected)
        assert (public["agent_model_id"], public["agent_reasoning_effort"], public["agent_service_tier"]) == (
            "gpt-6.1-sol", "high", "fast")
        assert "codex_home" not in public and "codex_chat_configuration" not in public
        assert runtime.store.load_session(old["session_id"])["codex_home"] == str(base)
        # Changing the machine default cannot redirect an exact old Session.
        runtime.adapters.clear()
        runtime.resume_session(session_id=old["session_id"], work_dir=tmp_path, objective="Inspect.")
        assert calls[-1]["codex_home_override"] == base
        configure(root)  # Empty settings restore the original service defaults.
        restored, _ = runtime.open_session(**open_args, mode="resume_latest")
        assert restored["codex_home"] == str(base)
        assert (gpt / "config.toml").read_text() == 'model = "gpt-6.1-sol"\nmodel_reasoning_effort = "max"\n'
        assert not runtime.store.messages(selected["session_id"])


def test_goal_codex_defaults_follow_chat_settings_when_coordination_uses_a_separate_root(tmp_path, monkeypatch):
    from loopx.chat import providers as chat_providers

    coordination = tmp_path / "coordination"
    registry = tmp_path / "registry.json"
    registry.write_text(
        json.dumps({"common_runtime_root": str(coordination), "goals": []}), encoding="utf-8"
    )
    runtime, root, base, gpt, calls = runtime_fixture(tmp_path, monkeypatch, registry_path=registry)
    # These are two different valid stores, so a mistaken fallback also fails
    # the test when both contain preferences.
    configure(coordination, model="other-model", reasoning_effort="low", service_tier="flex")
    original_coordination = read_machine_configuration(
        coordination, registry=build_builtin_machine_configuration_registry()
    )
    configure(root, codex_profile="codex-gpt", model="gpt-6.1-sol", reasoning_effort="high", service_tier="fast")
    discovered = []

    def catalog(_binary, *, codex_home):
        discovered.append(codex_home)
        return {"options": [{"value": "gpt-6.1-sol", "reasoning_efforts": ["high"]}]}

    monkeypatch.setattr(chat_providers, "codex_model_options", catalog)
    open_args = dict(goal_id="fixture", agent_id="codex", work_dir=tmp_path, objective="Inspect.")
    with closing(runtime):
        assert runtime.coordination_runtime_root == coordination
        runtime.inspect_agent_model_options("codex", work_dir=tmp_path, goal_id="fixture")
        selected, reused = runtime.open_session(**open_args, mode="new")
        assert not reused and discovered == [gpt]
        assert calls[-1]["codex_home_override"] == gpt
        assert (selected["agent_model_id"], selected["agent_reasoning_effort"], selected["agent_service_tier"]) == (
            "gpt-6.1-sol", "high", "fast"
        )
        configure(root)
        runtime.inspect_agent_model_options("codex", work_dir=tmp_path, goal_id="fixture")
        cleared, _ = runtime.open_session(**open_args, mode="new")
        assert discovered == [gpt, base]
        assert cleared["agent_model_id"] == "inherited-model"
        assert runtime.store.load_session(selected["session_id"])["codex_home"] == str(gpt)
        assert read_machine_configuration(
            coordination, registry=build_builtin_machine_configuration_registry()
        ) == original_coordination


def test_new_defaults_do_not_replace_an_active_turn_or_its_native_home(tmp_path, monkeypatch):
    runtime, root, base, _gpt, calls = runtime_fixture(tmp_path, monkeypatch)
    args = dict(goal_id="fixture", agent_id="codex", work_dir=tmp_path, objective="Inspect.")
    with closing(runtime):
        session, _ = runtime.open_session(**args, mode="new")
        runtime.store.create_turn(session["session_id"], client_turn_id="working", message="Existing work")
        configure(root, codex_profile="codex-gpt", model="gpt-6.1-sol", reasoning_effort="high", service_tier="fast")
        selected, reused = runtime.open_session(**args, mode="resume_latest")
        assert reused and selected["session_id"] == session["session_id"]
        assert selected["codex_home"] == str(base) and len(calls) == 1


@pytest.mark.parametrize("binding", ["active", "agent_loop", "attached", "task"])
def test_unavailable_new_profile_does_not_break_an_existing_execution_binding(tmp_path, monkeypatch, binding):
    runtime, root, base, _gpt, calls = runtime_fixture(tmp_path, monkeypatch)
    args = dict(goal_id="fixture", agent_id="codex", work_dir=tmp_path, objective="Inspect.")
    if binding == "task":
        args["channel_id"] = "task.fixture"
    with closing(runtime):
        if binding == "attached":
            session = runtime.store.create_session(goal_id="fixture", agent_id="codex",
                adapter_kind="codex_app_server", upstream_thread_id="original-host",
                session_mode="attached_host", host_surface="codex_app", channel_id="goal.fixture")
        else:
            session, _ = runtime.open_session(**args, mode="new")
        if binding == "active":
            runtime.store.create_turn(session["session_id"], client_turn_id="working", message="Keep existing work")
        elif binding == "agent_loop":
            from loopx.chat.runtime import CODEX_GOAL_CHAT_MODE
            runtime.store.update_session(session["session_id"], upstream_mode=CODEX_GOAL_CHAT_MODE)
        configure(root, codex_profile="codex-no-longer-installed", model="gpt-6.1-sol")
        selected, reused = runtime.open_session(**args, mode="resume_latest")
        assert reused and selected["session_id"] == session["session_id"]
        assert len(calls) == (0 if binding == "attached" else 1)
        assert selected.get("codex_home") == (None if binding == "attached" else str(base))


def test_missing_profile_is_actionable_for_a_new_ordinary_conversation(tmp_path, monkeypatch):
    runtime, root, _base, _gpt, calls = runtime_fixture(tmp_path, monkeypatch)
    with closing(runtime):
        configure(root, codex_profile="codex-no-longer-installed", model="gpt-6.1-sol")
        with pytest.raises(ValueError, match="profile is unavailable or ambiguous"):
            runtime.open_session(goal_id="fixture", agent_id="codex", work_dir=tmp_path, objective="Inspect.", mode="new")
        assert calls == []


@pytest.mark.parametrize("fields", [
    {"codex_profile": "../../private"}, {"codex_profile": "/tmp/account"},
    {"reasoning_effort": "invented"}, {"service_tier": "fast\nnext"},
    {"model": "bad\tmodel"}, {"api_key": "not-a-setting"},
])
def test_invalid_profiles_or_hidden_settings_fail_before_native_start(fields):
    with pytest.raises(ValueError):
        normalize_codex_chat_defaults({"schema_version": CODEX_CHAT_DEFAULTS_SCHEMA_VERSION, **fields})


def _write_fake_codex_app_server(tmp_path: Path, requests_log: Path, config_payload: dict[str, object]) -> Path:
    from tests.control_plane.host_process_fixture import write_python_host_fixture

    script = f"""#!{sys.executable}
import json, sys
log_path = {str(requests_log)!r}
config_payload = {config_payload!r}
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    method = msg.get("method")
    with open(log_path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(msg) + "\\n")
    if "id" not in msg:
        continue
    params = msg.get("params") or {{}}
    if method == "initialize":
        result = {{"serverInfo": {{"name": "fake-codex"}}}}
    elif method == "config/read":
        result = {{"config": config_payload}}
    elif method in {{"thread/start", "thread/resume"}}:
        cfg = params.get("config") or {{}}
        result = {{
            "thread": {{"id": params.get("threadId") or "steward-thread-1"}},
            "model": params.get("model"),
            "reasoningEffort": cfg.get("model_reasoning_effort"),
            "modelProvider": params.get("modelProvider") or config_payload.get("model_provider") or "openai",
        }}
    else:
        result = {{}}
    sys.stdout.write(json.dumps({{"id": msg["id"], "result": result}}) + "\\n")
    sys.stdout.flush()
"""
    return write_python_host_fixture(tmp_path / "fake-codex", script)


def test_steward_codex_vendor_default_inherits_custom_model_provider_on_start_and_resume(tmp_path, monkeypatch):
    from loopx.chat.manager import MANAGER_AGENT_OBJECTIVE, open_manager_session

    home = tmp_path / ".codex-custom"
    home.mkdir()
    (home / "config.toml").write_text(
        'model = "custom-endpoint-model"\n'
        'model_provider = "custom_gateway"\n'
        'model_reasoning_effort = "high"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.delenv("LOOPX_MANAGER_MODEL", raising=False)
    monkeypatch.delenv("LOOPX_MANAGER_REASONING_EFFORT", raising=False)
    requests_log = tmp_path / "codex-requests.jsonl"
    fake_bin = _write_fake_codex_app_server(
        tmp_path,
        requests_log,
        {
            "model": "custom-endpoint-model",
            "model_provider": "custom_gateway",
            "model_reasoning_effort": "high",
        },
    )
    store = ChatSessionStore(tmp_path / "runtime")
    controller = ChatRuntimeController(store=store, codex_bin=str(fake_bin))
    controller.codex_home = home
    with closing(controller):
        session, reused = open_manager_session(
            controller=controller,
            goal_id="goal-custom",
            work_dir=tmp_path,
            provider="lark",
            audience="goal-notice\0goal-custom\0chat-1",
        )
        assert not reused
        assert session["agent_model_id"] == "custom-endpoint-model"
        assert session["agent_reasoning_effort"] == "high"

    reopened = ChatRuntimeController(store=store, codex_bin=str(fake_bin))
    reopened.codex_home = home
    with closing(reopened):
        resumed, reused_again = open_manager_session(
            controller=reopened,
            goal_id="goal-custom",
            work_dir=tmp_path,
            provider="lark",
            audience="goal-notice\0goal-custom\0chat-1",
        )
        assert reused_again
        assert resumed["session_id"] == session["session_id"]
        assert resumed["agent_model_id"] == "custom-endpoint-model"
        assert resumed["agent_reasoning_effort"] == "high"

    records = [json.loads(line) for line in requests_log.read_text(encoding="utf-8").splitlines()]
    starts = [row["params"] for row in records if row.get("method") == "thread/start"]
    resumes = [row["params"] for row in records if row.get("method") == "thread/resume"]
    assert len(starts) == 1
    assert starts[0]["model"] == "custom-endpoint-model"
    assert starts[0]["config"]["model_reasoning_effort"] == "high"
    assert len(resumes) == 1
    assert resumes[0]["model"] == "custom-endpoint-model"
    assert resumes[0]["config"]["model_reasoning_effort"] == "high"
    assert MANAGER_AGENT_OBJECTIVE


@pytest.mark.parametrize("provider_line", ["", 'model_provider = "openai"\n'])
def test_steward_codex_vendor_default_keeps_builtin_default_for_openai_provider(
    tmp_path, monkeypatch, provider_line
):
    from loopx.chat.manager import MANAGER_MODEL_DEFAULT, MANAGER_REASONING_EFFORT_DEFAULT, open_manager_session

    home = tmp_path / ".codex-openai"
    home.mkdir()
    (home / "config.toml").write_text(
        f'{provider_line}model = "other-local-model"\nmodel_reasoning_effort = "low"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.delenv("LOOPX_MANAGER_MODEL", raising=False)
    monkeypatch.delenv("LOOPX_MANAGER_REASONING_EFFORT", raising=False)
    requests_log = tmp_path / "codex-requests.jsonl"
    fake_bin = _write_fake_codex_app_server(tmp_path, requests_log, {})
    store = ChatSessionStore(tmp_path / "runtime")
    controller = ChatRuntimeController(store=store, codex_bin=str(fake_bin))
    controller.codex_home = home
    with closing(controller):
        session, _ = open_manager_session(
            controller=controller,
            goal_id="goal-openai",
            work_dir=tmp_path,
            provider="lark",
            audience="goal-notice\0goal-openai\0chat-1",
        )
        assert session["agent_model_id"] == MANAGER_MODEL_DEFAULT
        assert session["agent_reasoning_effort"] == MANAGER_REASONING_EFFORT_DEFAULT


def test_steward_codex_explicit_override_outranks_custom_provider_config(tmp_path, monkeypatch):
    from loopx.chat.manager import open_manager_session

    home = tmp_path / ".codex-override"
    home.mkdir()
    (home / "config.toml").write_text(
        'model = "custom-endpoint-model"\n'
        'model_provider = "custom_gateway"\n'
        'model_reasoning_effort = "low"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("CODEX_HOME", str(home))
    monkeypatch.setenv("LOOPX_MANAGER_MODEL", "explicit-steward-model")
    monkeypatch.setenv("LOOPX_MANAGER_REASONING_EFFORT", "medium")
    requests_log = tmp_path / "codex-requests.jsonl"
    fake_bin = _write_fake_codex_app_server(tmp_path, requests_log, {})
    store = ChatSessionStore(tmp_path / "runtime")
    controller = ChatRuntimeController(store=store, codex_bin=str(fake_bin))
    controller.codex_home = home
    with closing(controller):
        session, _ = open_manager_session(
            controller=controller,
            goal_id="goal-override",
            work_dir=tmp_path,
            provider="lark",
            audience="goal-notice\0goal-override\0chat-1",
        )
        assert session["agent_model_id"] == "explicit-steward-model"
        assert session["agent_reasoning_effort"] == "medium"


def test_steward_codex_allocation_and_adapter_configuration_propagate_vendor_default_source(tmp_path):
    from loopx.capabilities.native_chat.model_settings import native_adapter_configuration
    from loopx.capabilities.steward_executor import allocation as alloc
    from loopx.chat.manager import MANAGER_AGENT_GOAL_ID, MANAGER_MODEL_SOURCE_VENDOR_DEFAULT

    codex_allocation = {
        "schema_version": alloc.MANAGER_EXECUTOR_ALLOCATION_SCHEMA_VERSION,
        "selection_policy": "preferred",
        "allocation_reason": "product_default",
        "executor_endpoint": "codex",
        "executor_endpoint_source": "product_default",
        "executor_endpoint_default_reason": "steward_channel_default",
        "configured_endpoint": None,
        "eligible_endpoints": [],
        "configuration_revision": "absent",
        "available": True,
        "model": "gpt-6.1-sol",
        "model_source": MANAGER_MODEL_SOURCE_VENDOR_DEFAULT,
        "reasoning_effort": "xhigh",
        "configured_model": None,
        "configured_reasoning_effort": None,
    }
    projected = alloc.manager_executor_model(codex_allocation)
    assert projected is not None
    assert projected["model_source"] == MANAGER_MODEL_SOURCE_VENDOR_DEFAULT
    assert "configured_reasoning_effort" not in projected

    controller = ChatRuntimeController(store=ChatSessionStore(tmp_path / "runtime"), codex_bin="fixture")
    with closing(controller):
        _, _, default_cfg = native_adapter_configuration(
            controller,
            agent_id="codex",
            goal_id=MANAGER_AGENT_GOAL_ID,
            objective="Inspect.",
            manager_runtime=None,
            executor_model=None,
            agent_config=None,
            execution_mode=False,
        )
        assert default_cfg["model_source"] == MANAGER_MODEL_SOURCE_VENDOR_DEFAULT
        assert "configured_reasoning_effort" not in default_cfg

        _, _, effort_only_cfg = native_adapter_configuration(
            controller,
            agent_id="codex",
            goal_id=MANAGER_AGENT_GOAL_ID,
            objective="Inspect.",
            manager_runtime=None,
            executor_model=None,
            agent_config={"reasoning_effort": "medium"},
            execution_mode=False,
        )
        assert effort_only_cfg["model_source"] == MANAGER_MODEL_SOURCE_VENDOR_DEFAULT
        assert effort_only_cfg["configured_reasoning_effort"] == "medium"

        _, _, explicit_model_cfg = native_adapter_configuration(
            controller,
            agent_id="codex",
            goal_id=MANAGER_AGENT_GOAL_ID,
            objective="Inspect.",
            manager_runtime=None,
            executor_model=None,
            agent_config={"model": "explicit-model"},
            execution_mode=False,
        )
        assert "model_source" not in explicit_model_cfg
