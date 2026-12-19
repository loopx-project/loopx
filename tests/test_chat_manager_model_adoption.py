"""A machine model edit reaches existing conversations at a Turn boundary.

The machine configuration and Chat store are real, isolated native stores.
Only the paid upstream adapter is substituted; release model evaluation owns
actual answer quality, separately from this lifecycle regression.
"""

import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_native_steward_private import finish, steward  # noqa: F401

from loopx.capabilities.machine_configuration.builtins import (
    build_builtin_machine_configuration_registry,
)
from loopx.capabilities.machine_configuration.store import configure_machine_configuration
from loopx.chat.agent import CodexChatAgentError
from loopx.chat.manager import (
    MANAGER_CONTEXT_VERSION,
    manager_channel_binding,
    manager_executor_allocation,
    manager_session_model_allocation,
    open_manager_session,
)
from loopx.chat.runtime import ChatRuntimeController, CodexAppServerAdapter
from loopx.chat.store import ChatSessionStore
from loopx.extensions.lark.conversation_identity import identity_ref


def configure(root, *, model, effort, endpoint="codex", policy="preferred", endpoint_models=None):
    document = {
        "schema_version": "loopx_machine_configuration_v0",
        "namespaces": {"steward_executor": {
            "schema_version": "steward_executor_machine_defaults_v1",
            "selection_policy": policy,
            "eligible_endpoints": ["antigravity", "codex"] if policy == "flexible" else [],
            "executor_endpoint": endpoint,
            "executor_model": model,
            "executor_reasoning_effort": effort,
            **({"endpoint_models": endpoint_models} if endpoint_models is not None else {}),
        }},
    }
    registry = build_builtin_machine_configuration_registry()
    preview = configure_machine_configuration(
        runtime_root=root, configuration=document, registry=registry, execute=False,
    )
    result = configure_machine_configuration(
        runtime_root=root, configuration=document, registry=registry, execute=True,
        expected_plan_revision=preview["plan_revision"],
    )
    assert result["readback_verified"] is True


class Adapter:
    def __init__(self, index):
        self.upstream_thread_id = f"upstream-{index}"
        self.closed = False

    def healthcheck(self):
        return not self.closed

    def close_session(self):
        self.closed = True


@pytest.fixture
def conversation(monkeypatch, tmp_path):
    root = tmp_path / "runtime"
    configure(root, model="gpt-6-sol", effort="xhigh")
    store = ChatSessionStore(root)
    runtime = ChatRuntimeController(store=store, codex_bin="codex")
    monkeypatch.setattr(runtime, "capabilities", lambda: [
        {"agent_id": "codex", "available": True, "adapter_kind": "codex_app_server"},
    ])
    starts = []

    def start(**kwargs):
        adapter = Adapter(len(starts))
        starts.append((kwargs, adapter))
        return adapter

    monkeypatch.setattr(runtime, "_start_adapter", start)
    session, _ = runtime.open_session(
        goal_id="loopx-manager", agent_id="codex", work_dir=tmp_path,
        objective="manager", mode="new", channel_id="manager.external.fixture",
        manager_executor_allocation=manager_executor_allocation(runtime, environ={}),
    )
    return root, store, runtime, session, starts


def test_api_primary_route_has_fresh_observation_without_reading_argon_quota(conversation, monkeypatch):
    import sys
    import time
    from types import ModuleType, SimpleNamespace
    import loopx.chat.manager as manager
    from loopx.capabilities.native_chat.antigravity_adapter import AntigravityAdapter

    root, _, runtime, _, _ = conversation
    configure(root, model="gemini-4-argon-high", effort="high", endpoint="antigravity", policy="flexible")
    calls = []
    module = ModuleType("loopx_codex_provider_routing.native")

    def route(**inputs):
        calls.append(inputs)
        return {"endpoint": "codex", "blocked_primary": None}

    module.NativeAccounts = lambda _: SimpleNamespace(steward_route=route, model_transport=lambda **_: None)
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr(manager, "operator_credential_resolution", lambda _: {"environ": {}})
    monkeypatch.setattr(AntigravityAdapter, "metadata_review_capacity",
        lambda **_: pytest.fail("API primary must not wait for an unrelated native quota read"))
    before = time.time()
    result = manager.manager_session_quota_route(runtime, {"agent_id": "antigravity", "upstream_thread_id": "original"})
    after = time.time()
    assert result["allocation"]["executor_endpoint"] == "codex"
    assert before <= result["observed_at"] <= after
    assert len(calls) == 1 and calls[0]["primary_capacity"] is None
    runtime.close()


def test_idle_conversation_adopts_model_preserving_context_and_authority(conversation):
    root, store, runtime, session, starts = conversation
    store.append_message(session["session_id"], role="user", text="Keep using public sources.")
    store.append_message(session["session_id"], role="agent", text="Understood.")
    configure(root, model="gpt-6.1-sol", effort="high")
    runtime._ensure_adapter(session, work_dir=root, objective="manager")
    updated = store.load_session(session["session_id"])
    assert starts[0][1].closed
    assert starts[1][0]["executor_model"] == {"model": "gpt-6.1-sol", "reasoning_effort": "high"}
    assert starts[1][0]["resume_thread_id"] is None
    assert starts[1][0]["history"] == [
        {"role": "user", "content": "Keep using public sources."},
        {"role": "assistant", "content": "Understood."},
    ]
    assert len(store.messages(session["session_id"])) == 2
    assert updated["channel_id"] == session["channel_id"]
    assert updated["agent_id"] == session["agent_id"]
    assert updated["manager_runtime_profile"] == "restricted"
    assert updated["manager_executor_allocation"]["executor_endpoint"] == "codex"
    binding = manager_channel_binding({}, session=updated, machine_defaults=runtime.steward_executor_defaults())
    assert (binding["model"], binding["reasoning_effort"]) == ("gpt-6.1-sol", "high")
    runtime._ensure_adapter(updated, work_dir=root, objective="manager")
    assert len(starts) == 2


def test_legacy_bound_steward_adopts_explicit_machine_model_once(conversation):
    root, store, runtime, session, starts = conversation
    sid = session["session_id"]
    legacy = {**store.load_session(sid), "agent_model_id": "gpt-6-sol", "agent_reasoning_effort": "xhigh"}
    legacy.pop("manager_executor_allocation", None)
    store._session_path(sid).write_text(json.dumps(legacy))  # retained pre-allocation disk format
    store.append_message(sid, role="user", text="Preserve the source of the requirement.")
    configure(root, model="gpt-6.1-sol", effort="high")
    runtime._ensure_adapter(legacy, work_dir=root, objective="manager")
    current = store.load_session(sid)
    assert starts[-1][0]["executor_model"] == {"model": "gpt-6.1-sol", "reasoning_effort": "high"}
    assert starts[-1][0]["history"] == [{"role": "user", "content": "Preserve the source of the requirement."}]
    assert current["channel_id"] == session["channel_id"]
    assert current["manager_executor_allocation"]["configured_model"] == "gpt-6.1-sol"
    count = len(starts)
    runtime._ensure_adapter(current, work_dir=root, objective="manager")
    assert len(starts) == count


def test_legacy_model_adoption_preserves_unset_fields_and_endpoint(conversation):
    root, store, runtime, session, _ = conversation
    legacy = {**session, "manager_executor_allocation": None,
              "agent_model_id": "gpt-6-sol", "agent_reasoning_effort": "xhigh"}
    configure(root, model=None, effort="high")
    allocation = manager_session_model_allocation(runtime, legacy)
    assert allocation["model"] == "gpt-6-sol" and allocation["reasoning_effort"] == "high"
    assert allocation["allocation_reason"] == "configured_preference"
    assert allocation["executor_endpoint_source"] == "machine_configuration"
    configure(root, model="gpt-6.1-sol", effort="high", endpoint="codex", policy="flexible")
    flex_allocation = manager_session_model_allocation(runtime, legacy)
    assert flex_allocation["allocation_reason"] != "user_explicit"
    configure(root, model="gemini-4-argon-high", effort="high", endpoint="antigravity")
    assert manager_session_model_allocation(runtime, legacy) is None


def test_readback_observation_does_not_cache_later_allocation(conversation, monkeypatch):
    _, store, runtime, session, _ = conversation
    before = store.load_session(session["session_id"])
    observed = []

    def capabilities():
        available = bool(observed)
        observed.append(available)
        return [{"agent_id": "codex", "available": available}]

    monkeypatch.setattr(runtime, "capabilities", capabilities)
    assert manager_executor_allocation(runtime, environ={},
        endpoint_capabilities=[{"agent_id": "codex", "available": True}])["available"] is True
    # An explicitly empty observation remains unknown, without a hidden retry.
    assert manager_executor_allocation(runtime, environ={}, endpoint_capabilities=[])["available"] is None
    assert observed == []
    assert manager_executor_allocation(runtime, environ={})["available"] is False
    assert manager_executor_allocation(runtime, environ={})["available"] is True
    assert observed == [False, True]
    assert store.load_session(session["session_id"]) == before


def test_restart_migrates_legacy_history_once_preserving_source_and_native_provenance(conversation):
    root, store, runtime, session, starts = conversation
    sid = session["session_id"]
    for index in range(40):
        store.append_message(sid, role="user" if index % 2 == 0 else "agent",
            text=f"Retain original constraint and result {index}.")
    before = store.messages(sid)
    legacy = store.update_session(sid, manager_context_version=20)
    runtime.adapters.pop(sid).close_session()  # the existing service restarted
    runtime._ensure_adapter(legacy, work_dir=root, objective="manager")
    current = store.load_session(sid)
    assert starts[-1][0]["resume_thread_id"] is None
    assert current["manager_context_version"] == MANAGER_CONTEXT_VERSION
    assert current["upstream_context_history"] == [{"thread_id": session["upstream_thread_id"],
        "manager_context_version": 20}]
    assert [item["content"] for item in starts[-1][0]["history"]] == [item["text"] for item in before]
    assert all(item["text"] not in starts[-1][0]["objective"] for item in before)
    assert store.messages(sid) == before and current["channel_id"] == session["channel_id"]
    runtime._ensure_adapter(current, work_dir=root, objective="manager")
    assert len(starts) == 2 and store.load_session(sid)["upstream_context_history"] == current["upstream_context_history"]
    with pytest.raises(ValueError, match="preserve"):
        store.update_session(sid, upstream_context_history=[])


@pytest.mark.parametrize("turn_status", ["starting", "running", "interrupting"])
def test_model_edit_never_replaces_an_in_flight_turn(conversation, turn_status):
    root, store, runtime, session, starts = conversation
    # Store transitions are covered independently; this fixture models the
    # boundary's public Turn readback without starting a paid provider.
    turn, _ = store.create_turn(session["session_id"], client_turn_id="original", message="Research this.")
    store.update_turn(session["session_id"], turn["turn_id"], status=turn_status)
    busy = store.update_session(session["session_id"], active_turn_id=turn["turn_id"], status="busy")
    configure(root, model="gpt-6.1-sol", effort="high")
    assert runtime._ensure_adapter(busy, work_dir=root, objective="manager") is starts[0][1]
    assert not starts[0][1].closed and len(starts) == 1
    assert store.load_session(session["session_id"])["manager_executor_allocation"]["model"] == "gpt-6-sol"
    assert store.load_turn(session["session_id"], turn["turn_id"])["status"] == turn_status


@pytest.mark.parametrize("explicit_acceptance", [False, True])
def test_accepted_queued_turn_can_adopt_before_starting_upstream(conversation, explicit_acceptance):
    root, store, runtime, session, starts = conversation
    turn, _ = store.create_turn(session["session_id"], client_turn_id="next", message="Continue.")
    queued = store.update_session(session["session_id"], active_turn_id=turn["turn_id"], status="busy")
    configure(root, model="gpt-6.1-sol", effort="high")
    with runtime._session_adapter_lock(session["session_id"]):
        runtime._ensure_adapter_locked(
            queued, work_dir=root, objective="manager",
            **({"accepted_turn_id": turn["turn_id"]} if explicit_acceptance else {}),
        )
    assert len(starts) == 2 and starts[0][1].closed
    assert store.load_session(session["session_id"])["active_turn_id"] == turn["turn_id"]
    assert starts[1][0]["executor_model"]["model"] == "gpt-6.1-sol"
    assert store.load_turn(session["session_id"], turn["turn_id"])["status"] == "queued"


def test_other_endpoint_edit_preserves_existing_endpoint_and_model(conversation):
    root, _store, runtime, session, starts = conversation
    configure(root, model="other-provider-model", effort="high", endpoint="dsh")
    assert runtime._ensure_adapter(session, work_dir=root, objective="manager") is starts[0][1]
    assert not starts[0][1].closed and len(starts) == 1


def test_failed_new_adapter_does_not_claim_the_new_model(conversation, monkeypatch):
    root, store, runtime, session, _starts = conversation
    configure(root, model="gpt-6.1-sol", effort="high")

    def fail(**_kwargs):
        raise RuntimeError("upstream unavailable")

    monkeypatch.setattr(runtime, "_start_adapter", fail)
    with pytest.raises(CodexChatAgentError, match="could not be restored"):
        runtime._ensure_adapter(session, work_dir=root, objective="manager")
    updated = store.load_session(session["session_id"])
    assert updated["status"] == "resume_failed"
    assert updated["manager_executor_allocation"]["model"] == "gpt-6-sol"


@pytest.fixture
def upstream_boundary(monkeypatch, tmp_path):
    """Keep public session opening and real history/model assembly in the path."""
    root = tmp_path / "runtime"
    store = ChatSessionStore(root)
    starts = []

    def start(**kwargs):
        transport = Adapter(len(starts))
        adapter = CodexAppServerAdapter(SimpleNamespace(
            thread_id=kwargs.get("resume_thread_id") or transport.upstream_thread_id,
            resolved_model=kwargs["model"],
            resolved_reasoning_effort=kwargs["reasoning_effort"],
            read_only_review=kwargs["read_only_review"],
            process=SimpleNamespace(poll=lambda: None if transport.healthcheck() else 0),
            close=transport.close_session,
        ))
        starts.append((kwargs, adapter))
        return adapter

    monkeypatch.setattr(CodexAppServerAdapter, "start", start)

    def controller():
        runtime = ChatRuntimeController(store=store, codex_bin="codex")
        monkeypatch.setattr(runtime, "capabilities", lambda: [
            {"agent_id": "codex", "available": True, "adapter_kind": "codex_app_server"},
        ])
        return runtime

    def open_conversation(runtime, **settings):
        return open_manager_session(
            controller=runtime, goal_id="loopx-manager", work_dir=tmp_path,
            provider="fixture", audience="owner", **settings,
        )[0]

    return root, store, controller, open_conversation, starts


@pytest.mark.parametrize("allocation_already_recorded", [False, True])
def test_legacy_observed_model_does_not_override_machine_model(upstream_boundary, allocation_already_recorded):
    root, store, controller, open_conversation, starts = upstream_boundary
    configure(root, model="gpt-6.1-sol", effort="xhigh")
    runtime = controller()
    session = open_conversation(runtime)
    sid = session["session_id"]
    store.append_message(sid, role="user", text="Keep the original scope.")
    messages = store.messages(sid)
    configure(root, model="gpt-6.2-sol", effort="xhigh")

    # A historical session has an observed model without a user selection.
    # A previous runtime may also have committed the new allocation even
    # though it reopened the provider with the model from that old observation.
    legacy = store.load_session(sid)
    legacy.pop("requested_agent_model_id")
    if allocation_already_recorded:
        allocation = manager_session_model_allocation(runtime, legacy)
        assert allocation["model"] == "gpt-6.2-sol"
        legacy["manager_executor_allocation"] = allocation
    store._session_path(sid).write_text(json.dumps(legacy))

    updated = open_conversation(runtime)

    assert updated["session_id"] == sid and updated["channel_id"] == session["channel_id"]
    assert (starts[-1][0]["model"], starts[-1][0]["reasoning_effort"]) == ("gpt-6.2-sol", "xhigh")
    assert updated["agent_model_id"] == updated["manager_executor_allocation"]["model"] == "gpt-6.2-sol"
    assert store.messages(sid) == messages
    assert starts[-1][0]["history"] == [{"role": "user", "content": "Keep the original scope."}]
    assert updated["upstream_context_history"][-1]["thread_id"] == session["upstream_thread_id"]

    open_conversation(runtime)
    assert len(starts) == 2


def test_explicit_session_model_survives_machine_default_edit(upstream_boundary):
    root, _, controller, open_conversation, starts = upstream_boundary
    configure(root, model="gpt-6-sol", effort="high")
    runtime = controller()
    session = open_conversation(runtime, agent_model_id="gpt-6.1-sol")
    configure(root, model="gpt-6.2-sol", effort="high")

    updated = open_conversation(runtime)
    assert updated["session_id"] == session["session_id"]
    assert starts[-1][0]["model"] == updated["agent_model_id"] == updated["requested_agent_model_id"] == "gpt-6.1-sol"


def test_unconfirmed_machine_model_does_not_replace_binding(upstream_boundary, monkeypatch):
    root, store, controller, open_conversation, starts = upstream_boundary
    configure(root, model="gpt-6.1-sol", effort="high")
    runtime = controller()
    session = open_conversation(runtime)
    configure(root, model="gpt-6.2-sol", effort="high")
    start = CodexAppServerAdapter.start

    def start_without_model_readback(**kwargs):
        adapter = start(**kwargs)
        adapter.session.resolved_model = None
        return adapter

    monkeypatch.setattr(CodexAppServerAdapter, "start", start_without_model_readback)
    with pytest.raises(CodexChatAgentError, match="could not be restored"):
        open_conversation(runtime)

    held = store.load_session(session["session_id"])
    assert held["upstream_thread_id"] == session["upstream_thread_id"]
    assert held["manager_executor_allocation"] == session["manager_executor_allocation"]
    assert held["agent_model_id"] == "gpt-6.1-sol" and not starts[-1][1].healthcheck()


@pytest.mark.parametrize("refresh_context", [False, True])
def test_model_edit_keeps_early_context_through_public_resume(upstream_boundary, refresh_context):
    root, store, controller, open_conversation, starts = upstream_boundary
    configure(root, model="gpt-6-sol", effort="xhigh")
    runtime = controller()
    session = open_conversation(runtime)
    messages = ["Use public sources only; never publish this report."] + [
        f"Research note {index}." for index in range(13)
    ]
    for text in messages:
        store.append_message(session["session_id"], role="user", text=text)
    if refresh_context:
        store.update_session(session["session_id"], manager_context_version=MANAGER_CONTEXT_VERSION - 1)
    configure(root, model="gpt-6.1-sol", effort="high")

    updated = open_conversation(runtime)

    assert (starts[-1][0]["model"], starts[-1][0]["reasoning_effort"]) == ("gpt-6.1-sol", "high")
    assert len(store.messages(session["session_id"])) == 14
    # Model adoption, including an accompanying context/tool migration, starts
    # fresh with the whole visible conversation. Empty native threads need not
    # have a persisted rollout, so a model edit cannot assume resumability.
    assert starts[-1][0]["resume_thread_id"] is None
    assert updated["upstream_thread_id"] != session["upstream_thread_id"]
    # Native history is restored once, separately from the repeated objective.
    assert [item["content"] for item in starts[-1][0]["history"]] == messages
    assert all(text not in starts[-1][0]["objective"] for text in messages)


@pytest.mark.parametrize("source", ["working", "stale_context", "missing_rollout", "wrong_provider"])
def test_bound_steward_model_edit_uses_original_native_checkpoint(steward, monkeypatch, source):  # noqa: F811
    from loopx.capabilities.native_chat import codex_auth

    store, runtime, provider, transport, binding, capture, workspace = steward
    home = workspace.parent / "codex-home"
    home.mkdir()
    runtime.codex_home = home
    monkeypatch.setattr(codex_auth, "conversation_account_epoch", lambda *args, **kwargs: ("revision", "slot"))
    fake = Path(runtime.codex_bin)
    fake.write_text(fake.read_text().replace(
        'result = {"thread": {"id": "durable-thread"}}',
        'result = {"thread": {"id": "durable-thread"}, "modelProvider": "openai",\n'
        '                  "model": request["params"].get("model"),\n'
        '                  "reasoningEffort": request["params"].get("config", {}).get("model_reasoning_effort")}',
    ))
    configure(store.root.parent, model="gpt-6.1-sol", effort="xhigh")
    event = provider.event("steward-app", "original-checkpoint", "Keep the original evidence.")
    transport.admit("steward-app", event)
    original = transport.core.read_request(identity_ref(binding["provider_ref"], event["message_id"]))
    assert finish(runtime, original)["status"] == "completed"
    sid = original["session_id"]
    session = store.load_session(sid)
    checkpoint = session["native_working_checkpoint"]
    thread_id = checkpoint["thread_id"]
    assert thread_id == session["upstream_thread_id"]
    rollout = home / "sessions" / "original.jsonl"
    rollout.parent.mkdir()
    rollout.write_text(json.dumps({"type": "session_meta", "payload": {
        "id": thread_id, "model_provider": "different-provider" if source == "wrong_provider" else "openai",
    }}) + "\n")
    with sqlite3.connect(home / "state_1.sqlite") as database:
        database.execute("CREATE TABLE threads (id TEXT, rollout_path TEXT, archived INTEGER)")
        database.execute("INSERT INTO threads VALUES (?, ?, 0)", (thread_id, str(rollout)))
    if source == "missing_rollout":
        rollout.unlink()
    if source == "stale_context":
        store.update_session(sid, manager_context_version=MANAGER_CONTEXT_VERSION - 1)
    old_turn = store.load_turn(sid, original["turn_id"])
    configure(store.root.parent, model="gpt-6.2-sol", effort="high")
    turn, _ = store.create_queued_turn(sid, client_turn_id="next-original", message="Next question.", origin="lark")
    queued = store.update_session(sid, active_turn_id=turn["turn_id"], status="busy")
    history = store.messages(sid)
    offset = capture.stat().st_size

    if source in {"missing_rollout", "wrong_provider"}:
        with pytest.raises(CodexChatAgentError, match="could not be restored"):
            runtime._ensure_adapter(queued, work_dir=workspace, objective="manager")
        assert capture.stat().st_size == offset
        assert store.load_session(sid)["agent_model_id"] == "gpt-6.1-sol"
    else:
        runtime._ensure_adapter(queued, work_dir=workspace, objective="manager")
        calls = [json.loads(line) for line in capture.read_bytes()[offset:].splitlines()]
        method = "thread/resume" if source == "working" else "thread/start"
        assert [call["method"] for call in calls
                if call["method"] in {"thread/resume", "thread/start", "thread/fork"}] == [method]
        options = next(call["params"] for call in calls if call["method"] == method)
        assert options["model"] == "gpt-6.2-sol" and options["config"]["model_reasoning_effort"] == "high"
        assert all(call["method"] not in {"turn/start", "thread/compact/start"} for call in calls)
        if source == "working":
            assert options["threadId"] == thread_id
            assert all(call["method"] != "thread/inject_items" for call in calls)
            assert store.load_session(sid)["upstream_thread_id"] == thread_id
        else:
            assert any(call["method"] == "thread/inject_items" for call in calls)
        preparation = store.load_turn(sid, turn["turn_id"])["native_context_preparation"]
        assert preparation["planned_method"] == method
        assert preparation["manager_context_migration"] is (source == "stale_context")
        assert store.load_session(sid)["agent_model_id"] == "gpt-6.2-sol"
    assert store.load_turn(sid, original["turn_id"]) == old_turn
    assert store.load_turn(sid, turn["turn_id"])["status"] == "queued"
    assert store.load_session(sid)["active_turn_id"] == turn["turn_id"]
    assert store.messages(sid) == history


@pytest.mark.parametrize("policy,effort,expected_effort", [
    ("pinned", None, "low"),
    ("preferred", "medium", "medium"),
])
def test_restart_then_policy_or_effort_edit_keeps_unedited_model(
    upstream_boundary, monkeypatch, policy, effort, expected_effort,
):
    root, _store, controller, open_conversation, starts = upstream_boundary
    configure(root, model=None, effort=None)
    monkeypatch.setenv("LOOPX_MANAGER_MODEL", "gpt-6-sol")
    monkeypatch.setenv("LOOPX_MANAGER_REASONING_EFFORT", "low")
    session = open_conversation(controller())
    monkeypatch.setenv("LOOPX_MANAGER_MODEL", "gpt-6.1-sol")
    monkeypatch.setenv("LOOPX_MANAGER_REASONING_EFFORT", "high")
    restarted = controller()
    restored = open_conversation(restarted)
    assert restored["manager_executor_allocation"]["model"] == "gpt-6-sol"
    before = len(starts)

    configure(root, model=None, effort=effort, policy=policy)
    updated = open_conversation(restarted)

    allocation = updated["manager_executor_allocation"]
    assert (allocation["model"], allocation["reasoning_effort"]) == ("gpt-6-sol", expected_effort)
    if effort is None:
        assert updated["upstream_thread_id"] == session["upstream_thread_id"]
        assert len(starts) == before  # Policy-only edits do not restart a provider.
    else:
        assert updated["upstream_thread_id"] != session["upstream_thread_id"]
    again = open_conversation(controller())
    assert again["manager_executor_allocation"] == allocation


def test_model_only_edit_keeps_persisted_effort(upstream_boundary, monkeypatch):
    root, _store, controller, open_conversation, starts = upstream_boundary
    configure(root, model=None, effort=None)
    monkeypatch.setenv("LOOPX_MANAGER_MODEL", "gpt-6-sol")
    monkeypatch.setenv("LOOPX_MANAGER_REASONING_EFFORT", "low")
    open_conversation(controller())
    monkeypatch.setenv("LOOPX_MANAGER_MODEL", "gpt-6.1-sol")
    monkeypatch.setenv("LOOPX_MANAGER_REASONING_EFFORT", "high")
    configure(root, model="gpt-6-luna", effort=None)

    updated = open_conversation(controller())

    assert updated["manager_executor_allocation"]["reasoning_effort"] == "low"
    assert (starts[-1][0]["model"], starts[-1][0]["reasoning_effort"]) == ("gpt-6-luna", "low")


@pytest.mark.parametrize("clear_model", [True, False])
def test_explicit_clear_resolves_only_the_cleared_field(upstream_boundary, monkeypatch, clear_model):
    root, _store, controller, open_conversation, starts = upstream_boundary
    configure(root, model="gpt-6.1-sol", effort="high")
    monkeypatch.setenv("LOOPX_MANAGER_MODEL", "gpt-6-sol")
    monkeypatch.setenv("LOOPX_MANAGER_REASONING_EFFORT", "low")
    runtime = controller()
    open_conversation(runtime)
    configure(root, model=None if clear_model else "gpt-6.1-sol", effort="high" if clear_model else None)

    updated = open_conversation(runtime)

    expected = ("gpt-6-sol", "high") if clear_model else ("gpt-6.1-sol", "low")
    assert (starts[-1][0]["model"], starts[-1][0]["reasoning_effort"]) == expected
    assert (updated["manager_executor_allocation"]["model"],
            updated["manager_executor_allocation"]["reasoning_effort"]) == expected


def test_same_effective_value_still_records_explicit_selection_before_clear(upstream_boundary, monkeypatch):
    root, _store, controller, open_conversation, starts = upstream_boundary
    configure(root, model=None, effort=None)
    monkeypatch.setenv("LOOPX_MANAGER_MODEL", "gpt-6-sol")
    monkeypatch.setenv("LOOPX_MANAGER_REASONING_EFFORT", "low")
    runtime = controller()
    open_conversation(runtime)
    configure(root, model=None, effort="low")
    open_conversation(runtime)
    monkeypatch.setenv("LOOPX_MANAGER_MODEL", "gpt-6.1-sol")
    monkeypatch.setenv("LOOPX_MANAGER_REASONING_EFFORT", "high")
    configure(root, model=None, effort=None)

    updated = open_conversation(runtime)

    assert (starts[-1][0]["model"], starts[-1][0]["reasoning_effort"]) == ("gpt-6-sol", "high")
    assert updated["manager_executor_allocation"]["model"] == "gpt-6-sol"


@pytest.mark.parametrize("status,client,fault", [("queued", "new-input", None), ("running", "new-input", None),
    ("queued", "external-original-recovery-22-quota-1", None),
    ("queued", "new-input", "startup"), ("queued", "new-input", "configuration")])
def test_quota_fallback_keeps_original_session_and_only_routes_unstarted_input(monkeypatch, tmp_path, status, client, fault):
    import loopx.chat.runtime as runtime_module
    root = tmp_path / "runtime"
    configure(root, model="gemini-4-argon-high", effort="high", endpoint="antigravity", policy="flexible")
    store = ChatSessionStore(root)
    runtime = ChatRuntimeController(store=store, codex_bin="codex")
    capabilities = [{"agent_id": name, "available": True, "adapter_kind": kind} for name, kind in
        [("antigravity", "antigravity_ls"), ("codex", "codex_app_server")]]
    monkeypatch.setattr(runtime, "capabilities", lambda: capabilities)
    starts = []

    def start(**kwargs):
        if len(starts) == 1 and fault == "startup":
            raise ValueError("Synthetic provider startup failure")
        if len(starts) == 1 and fault == "configuration":
            configure(root, model="gemini-4-argon-high", effort="high", endpoint="antigravity", policy="pinned")
        adapter = Adapter(len(starts))
        adapter.current_model_id = kwargs["executor_model"]["model"]
        starts.append((kwargs, adapter))
        return adapter

    monkeypatch.setattr(runtime, "_start_adapter", start)
    original, _ = runtime.open_session(goal_id="loopx-manager", agent_id="antigravity",
        work_dir=tmp_path, objective="manager", mode="new", channel_id="manager.external.fixture",
        manager_executor_allocation=manager_executor_allocation(runtime, environ={}))
    sid = original["session_id"]
    store.update_session(sid, agent_model_id="gemini-4-argon-high")
    for i in range(30):
        store.append_message(sid, role="agent", text=f"Long historical response {i} " + "x" * 6000)
    store.append_message(sid, role="user", text="Keep the original audience and outstanding work.")
    turn, _ = store.create_turn(sid, client_turn_id=client, message="New work.")
    store.update_turn(sid, turn["turn_id"], status=status)
    queued = store.update_session(sid, active_turn_id=turn["turn_id"], status="busy")
    fallback = manager_executor_allocation(runtime, environ={}, endpoint_capabilities=[
        {**row, "available": row["agent_id"] == "codex"} for row in capabilities])
    observed = []
    monkeypatch.setattr(runtime_module, "manager_session_quota_route", lambda *args:
        observed.append(True) or {"allocation": fallback, "blocked_primary": None})
    before = store.load_turn(sid, turn["turn_id"])
    if fault:
        with pytest.raises(CodexChatAgentError):
            runtime._ensure_adapter(queued, work_dir=root, objective="manager")
        held = store.load_session(sid)
        assert held["agent_id"] == "antigravity" and held["upstream_thread_id"] == original["upstream_thread_id"]
        assert not held.get("upstream_context_history")
        recorded = store.load_turn(sid, turn["turn_id"])
        preparation = recorded.pop("native_context_preparation")
        assert recorded == before
        assert preparation["source_thread_id"] == original["upstream_thread_id"]
        assert preparation["planned_method"] == "thread/start" and preparation["executor_reallocated"] is True
        return
    runtime._ensure_adapter(queued, work_dir=root, objective="manager")
    current = store.load_session(sid)
    if status == "queued" and client == "new-input":
        assert observed == [True] and len(starts) == 2
        assert current["agent_id"] == current["executor_endpoint_id"] == "codex"
        assert current["agent_model_id"] == "gpt-6.1-sol" and current["upstream_mode"] == "chat"
        assert current["channel_id"] == original["channel_id"] and current["active_turn_id"] == turn["turn_id"]
        assert current["upstream_context_history"][-1]["thread_id"] == original["upstream_thread_id"]
        assert current["upstream_context_history"][-1]["agent_id"] == "antigravity"
        assert starts[-1][0]["agent_id"] == "codex" and starts[-1][0]["resume_thread_id"] is None
        assert starts[-1][0]["history"][-1] == {"role": "user", "content": "Keep the original audience and outstanding work."}
        assert len(starts[-1][0]["history"]) < 24
        assert "Long historical response 0 " in store.messages(sid)[0]["text"]
    else:
        assert observed == [] and len(starts) == 1 and current["agent_id"] == "antigravity"
    recorded = store.load_turn(sid, turn["turn_id"])
    preparation = recorded.pop("native_context_preparation", None)
    assert recorded == before
    if status == "queued" and client == "new-input":
        assert preparation["source_thread_id"] == original["upstream_thread_id"]
        assert preparation["planned_method"] == "thread/start" and preparation["history_message_count"] == len(starts[-1][0]["history"])
    else:
        assert preparation is None

    if status == "queued" and client == "new-input":
        store.update_turn(sid, turn["turn_id"], status="completed")
        store.update_session(sid, active_turn_id=None, status="ready")
        next_turn, _ = store.create_turn(sid, client_turn_id="after-reset", message="Next authorized input")
        store.update_turn(sid, next_turn["turn_id"], status="queued")
        queued = store.update_session(sid, active_turn_id=next_turn["turn_id"], status="busy")
        primary = manager_executor_allocation(runtime, environ={})
        monkeypatch.setattr(runtime_module, "manager_session_quota_route", lambda *args:
            {"allocation": primary, "blocked_primary": None})
        runtime._ensure_adapter(queued, work_dir=root, objective="manager")
        restored = store.load_session(sid)
        assert restored["agent_id"] == "antigravity" and restored["agent_model_id"] == "gemini-4-argon-high"
        assert [item["agent_id"] for item in restored["upstream_context_history"]] == ["antigravity", "codex"]
        assert restored["channel_id"] == original["channel_id"]


def test_proven_quota_recovery_opens_fresh_context_when_codex_already_owns_the_session(conversation, monkeypatch):
    from types import SimpleNamespace
    import loopx.chat.runtime as runtime_module
    from loopx.capabilities.native_chat.external_conversations import ChatExternalConversations

    root, store, runtime, session, starts = conversation
    configure(root, model="gemini-4-argon-high", effort="high", endpoint="antigravity", policy="flexible")
    capabilities = [{"agent_id": name, "available": name == "codex", "adapter_kind": kind} for name, kind in
        [("antigravity", "antigravity_ls"), ("codex", "codex_app_server")]]
    monkeypatch.setattr(runtime, "capabilities", lambda: capabilities)
    allocation = manager_executor_allocation(runtime, environ={}, endpoint_capabilities=capabilities)
    session = store.update_session(session["session_id"], manager_executor_allocation=allocation,
        agent_model_id="gpt-6.1-sol")
    assert runtime_module.manager_session_model_allocation(runtime, session) is None
    store.append_message(session["session_id"], role="user", text="Keep the original source and completed work.")
    turn, _ = store.create_queued_turn(session["session_id"], client_turn_id="external-original-recovery-22-quota-1",
        message="Continue the proven unstarted request", origin="lark")
    session = store.update_session(session["session_id"], active_turn_id=turn["turn_id"], status="busy")
    runtime.project_contexts.conversation_bindings = SimpleNamespace()
    monkeypatch.setattr(ChatExternalConversations, "queued_recovery_context", lambda *_:
        {"quota_attempt": 1, "quota_executor": "codex"})
    monkeypatch.setattr(runtime_module, "manager_session_quota_route", lambda *_:
        {"allocation": allocation, "blocked_primary": None})
    runtime._ensure_adapter(session, work_dir=root, objective="manager")
    assert len(starts) == 2 and starts[0][1].closed
    assert starts[1][0]["resume_thread_id"] is None  # A formatter's native permissions cannot become business permissions.
    assert starts[1][0]["read_only_review"] is False and starts[1][0]["metadata_review_context"] is None
    assert starts[1][0]["history"] == [{"role": "user", "content": "Keep the original source and completed work."}]
    assert store.load_turn(session["session_id"], turn["turn_id"])["status"] == "queued"


@pytest.mark.parametrize("status", ["queued", "running"])
def test_native_account_epoch_reopens_only_unstarted_codex_adapter(conversation, monkeypatch, status):
    import sys
    from types import ModuleType
    root, store, runtime, session, starts = conversation
    sid = session["session_id"]
    parent, module = ModuleType("loopx_codex_provider_routing"), ModuleType("loopx_codex_provider_routing.native")
    epoch = ["new-owner-revision", "subscription-b"]
    observed = []
    class Accounts:
        def __init__(self, path):
            assert path == runtime.coordination_runtime_root
        def model_transport(self, **_parameters):
            return None
        def conversation_epoch(self, *, codex_home, consumer="worker", model=None):
            assert consumer == "steward"
            observed.append(codex_home)
            return tuple(epoch)
    module.NativeAccounts = Accounts
    monkeypatch.setitem(sys.modules, parent.__name__, parent)
    monkeypatch.setitem(sys.modules, module.__name__, module)
    turn, _ = store.create_turn(sid, client_turn_id="new-message", message="Current authorized work")
    store.update_turn(sid, turn["turn_id"], status=status)
    queued = store.update_session(sid, active_turn_id=turn["turn_id"], status="busy")
    before = store.load_turn(sid, turn["turn_id"])
    runtime._ensure_adapter(queued, work_dir=root, objective="manager")
    if status == "queued":
        assert len(starts) == 2 and observed == [runtime.codex_home]
        assert starts[-1][0]["resume_thread_id"] == session["upstream_thread_id"]
        assert starts[-1][0]["history"] is None
        # Same owner revision does not churn the connection on an idle read.
        runtime._ensure_adapter(store.load_session(sid), work_dir=root, objective="manager")
        assert len(starts) == 2
    else:
        assert len(starts) == 1 and not observed
    recorded = store.load_turn(sid, turn["turn_id"])
    preparation = recorded.pop("native_context_preparation", None)
    assert recorded == before
    if status == "queued":
        assert preparation["planned_method"] == "thread/resume" and preparation["history_message_count"] == 0
    else:
        assert preparation is None


def test_manager_session_model_allocation_ignores_partial_pre_v0_record(conversation) -> None:
    root, _store, runtime, session, _starts = conversation
    configure(root, model="gpt-6.1-sol", effort="high", endpoint="codex", policy="preferred")
    partial_allocation = {
        "schema_version": 1,
        "selection_policy": "preferred",
    }
    partial_session = {**session, "manager_executor_allocation": partial_allocation}
    assert manager_session_model_allocation(runtime, partial_session) is None
    assert partial_session["manager_executor_allocation"] == partial_allocation


def test_codex_primary_flexible_quota_route_selects_carbon_and_restores_codex(conversation, monkeypatch):
    import sys
    from datetime import datetime, timedelta, timezone
    from types import ModuleType
    from loopx.capabilities.native_chat.antigravity_adapter import AntigravityAdapter
    from loopx.chat.manager import manager_session_quota_route

    root, store, runtime, session, _starts = conversation
    configure(root, model="gpt-6.2-sol", effort="xhigh", endpoint="codex", policy="flexible")
    store.update_session(session["session_id"], upstream_thread_id="codex-thread-1",
        agent_model_id="gpt-6.2-sol", agent_reasoning_effort="xhigh")

    parent = ModuleType("loopx_codex_provider_routing")
    module = ModuleType("loopx_codex_provider_routing.native")

    class Accounts:
        def __init__(self, path):
            assert path == runtime.coordination_runtime_root

        def model_transport(self, **_parameters):
            return None

        def steward_route(self, *, codex_home, primary, pool, current, primary_capacity,
                          fallback_capacity=None, blocked_primary=None, model=None):
            assert primary == "codex" and set(pool) == {"codex", "antigravity"}
            if current == "antigravity":
                return {"endpoint": "codex", "blocked_primary": blocked_primary}
            if fallback_capacity is None:
                return {"endpoint": None, "blocked_primary": blocked_primary}
            return {"endpoint": "antigravity", "blocked_primary": blocked_primary}

    module.NativeAccounts = Accounts
    monkeypatch.setitem(sys.modules, parent.__name__, parent)
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr(runtime, "capabilities", lambda: [
        {"agent_id": "codex", "available": True},
        {"agent_id": "antigravity", "available": True},
    ])
    monkeypatch.setattr(
        AntigravityAdapter,
        "endpoint_model_capacity",
        staticmethod(lambda *, model_id, **_kw: {
            "observed_at": 1767225600.0,
            "account_ref": "b" * 64,
            "model_id": model_id,
            "execution_id": "probe-1",
            "remaining_fraction": 0.99,
            "reset_time": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
            "quota_exhausted": False,
            "normal_completion": True,
        }),
    )

    loaded = store.load_session(session["session_id"])
    neutral_route = manager_session_quota_route(runtime, loaded)
    assert neutral_route is not None
    neutral_alloc = neutral_route["allocation"]
    assert neutral_alloc["executor_endpoint"] == "antigravity"
    assert neutral_alloc["model"] == "gemini-4-argon-high"
    assert neutral_alloc["model_source"] == "vendor_default"
    assert neutral_alloc["reasoning_effort"] == "high"
    assert neutral_alloc["configured_model"] is None

    configure(
        root,
        model="gpt-6.2-sol",
        effort="xhigh",
        endpoint="codex",
        policy="flexible",
        endpoint_models={"antigravity": {"model": "gemini-4-carbon-high", "reasoning_effort": "high"}},
    )
    routed_to_ag = manager_session_quota_route(runtime, loaded)
    assert routed_to_ag is not None
    alloc_ag = routed_to_ag["allocation"]
    assert alloc_ag["executor_endpoint"] == "antigravity"
    assert alloc_ag["allocation_reason"] == "flexible_availability_fallback"
    assert alloc_ag["model"] == "gemini-4-carbon-high"
    assert alloc_ag["model_source"] == "machine_configuration"
    assert alloc_ag["reasoning_effort"] == "high"
    assert alloc_ag["configured_model"] == "gemini-4-carbon-high"
    assert alloc_ag["configured_reasoning_effort"] == "high"

    # Store transition preserves Codex provenance and allows subsequent recovery back to Codex.
    turn1, _ = store.create_turn(session["session_id"], client_turn_id="switch-ag", message="Switch to Carbon")
    store.update_session(
        session["session_id"],
        status="ready",
        active_turn_id=turn1["turn_id"],
        expected_upstream_thread_id="codex-thread-1",
        agent_id="antigravity",
        executor_endpoint_id="antigravity",
        adapter_kind="antigravity_ls",
        upstream_mode="default",
        upstream_thread_id="ag-cascade-1",
        agent_model_id=alloc_ag["model"],
        agent_reasoning_effort=alloc_ag["reasoning_effort"],
        manager_executor_allocation=alloc_ag,
        upstream_context_history=[{
            "thread_id": "codex-thread-1",
            "manager_context_version": loaded.get("manager_context_version"),
            "agent_id": "codex",
            "agent_model_id": "gpt-6.2-sol",
        }],
    )
    store.update_turn(session["session_id"], turn1["turn_id"], status="completed")
    store.update_session(session["session_id"], active_turn_id=None)

    on_ag = store.load_session(session["session_id"])
    routed_back = manager_session_quota_route(runtime, on_ag)
    assert routed_back is not None
    alloc_codex = routed_back["allocation"]
    assert alloc_codex["executor_endpoint"] == "codex"
    assert alloc_codex["model"] == "gpt-6.2-sol"
    assert alloc_codex["reasoning_effort"] == "xhigh"

    turn2, _ = store.create_turn(session["session_id"], client_turn_id="restore-codex", message="Back to Codex")
    store.update_session(
        session["session_id"],
        status="ready",
        active_turn_id=turn2["turn_id"],
        expected_upstream_thread_id="ag-cascade-1",
        agent_id="codex",
        executor_endpoint_id="codex",
        adapter_kind="codex_app_server",
        upstream_mode="chat",
        upstream_thread_id="codex-thread-2",
        agent_model_id=alloc_codex["model"],
        agent_reasoning_effort=alloc_codex["reasoning_effort"],
        manager_executor_allocation=alloc_codex,
        upstream_context_history=[
            *on_ag["upstream_context_history"],
            {
                "thread_id": "ag-cascade-1",
                "manager_context_version": on_ag.get("manager_context_version"),
                "agent_id": "antigravity",
                "agent_model_id": "gemini-4-carbon-high",
            },
        ],
    )
    assert store.load_session(session["session_id"])["agent_id"] == "codex"


def test_codex_to_antigravity_failover_resolves_short_alias_endpoint_model(conversation, monkeypatch):
    import sys
    from datetime import datetime, timedelta, timezone
    from types import ModuleType
    from loopx.capabilities.native_chat import antigravity_adapter
    from loopx.chat.manager import manager_session_quota_route

    root, store, runtime, session, _starts = conversation
    store.update_session(
        session["session_id"],
        upstream_thread_id="codex-thread-1",
        agent_model_id="gpt-6.2-sol",
        agent_reasoning_effort="xhigh",
    )

    parent = ModuleType("loopx_codex_provider_routing")
    module = ModuleType("loopx_codex_provider_routing.native")

    class Accounts:
        def __init__(self, path):
            assert path == runtime.coordination_runtime_root

        def model_transport(self, **_parameters):
            return None

        def steward_route(self, *, codex_home, primary, pool, current, primary_capacity,
                          fallback_capacity=None, blocked_primary=None, model=None):
            if fallback_capacity is None:
                return {"endpoint": None, "blocked_primary": blocked_primary}
            return {"endpoint": "antigravity", "blocked_primary": blocked_primary}

    module.NativeAccounts = Accounts
    monkeypatch.setitem(sys.modules, parent.__name__, parent)
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr(runtime, "capabilities", lambda: [
        {"agent_id": "codex", "available": True},
        {"agent_id": "antigravity", "available": True},
    ])
    reset = (datetime.now(timezone.utc) + timedelta(days=1)).isoformat()
    monkeypatch.setattr(
        antigravity_adapter,
        "discover_antigravity_language_server",
        lambda **_kw: {"url": "http://127.0.0.1:4321", "csrf_token": "tok"},
    )
    monkeypatch.setattr(
        antigravity_adapter,
        "_rpc_post",
        lambda _url, _tok, method, _payload, **_kw: {
            "userStatus": {
                "email": "synthetic@invalid.example",
                "cascadeModelConfigData": {
                    "clientModelConfigs": [
                        {
                            "label": "Gemini 4 Carbon (High)",
                            "modelOrAlias": {"model": "MODEL_PLACEHOLDER_M427"},
                            "quotaInfo": {"remainingFraction": 0.91, "resetTime": reset},
                        },
                        {
                            "label": "Gemini 4 Carbon (Medium)",
                            "modelOrAlias": {"model": "MODEL_PLACEHOLDER_M437"},
                            "quotaInfo": {"remainingFraction": 0.77, "resetTime": reset},
                        },
                    ]
                },
            }
        } if method == "GetUserStatus" else {},
    )

    loaded = store.load_session(session["session_id"])

    # Alias with explicit effort resolves to gemini-4-carbon-medium and passes quota route.
    configure(
        root,
        model="gpt-6.2-sol",
        effort="xhigh",
        endpoint="codex",
        policy="flexible",
        endpoint_models={"antigravity": {"model": "carbon", "reasoning_effort": "medium"}},
    )
    routed_medium = manager_session_quota_route(runtime, loaded)
    assert routed_medium is not None
    alloc_medium = routed_medium["allocation"]
    assert alloc_medium["executor_endpoint"] == "antigravity"
    assert alloc_medium["allocation_reason"] == "flexible_availability_fallback"
    assert alloc_medium["model"] == "carbon"
    assert alloc_medium["reasoning_effort"] == "medium"

    # Alias without explicit effort defaults to high (gemini-4-carbon-high).
    configure(
        root,
        model="gpt-6.2-sol",
        effort="xhigh",
        endpoint="codex",
        policy="flexible",
        endpoint_models={"antigravity": {"model": "carbon"}},
    )
    routed_high = manager_session_quota_route(runtime, loaded)
    assert routed_high is not None
    alloc_high = routed_high["allocation"]
    assert alloc_high["executor_endpoint"] == "antigravity"
    assert alloc_high["model"] == "carbon"
    assert alloc_high["reasoning_effort"] == "high"


def test_antigravity_primary_switch_probes_configured_model_and_clears_stale_argon_block(
    conversation, monkeypatch,
):
    import sys
    from datetime import datetime, timedelta, timezone
    from types import ModuleType
    from loopx.capabilities.native_chat.antigravity_adapter import AntigravityAdapter
    from loopx.chat.manager import manager_session_quota_route

    root, store, runtime, session, _starts = conversation
    configure(
        root,
        model="gemini-4-carbon-high",
        effort="high",
        endpoint="antigravity",
        policy="flexible",
        endpoint_models={
            "antigravity": {"model": "gemini-4-carbon-high", "reasoning_effort": "high"},
            "codex": {"model": "gpt-6.2-sol", "reasoning_effort": "xhigh"},
        },
    )

    parent = ModuleType("loopx_codex_provider_routing")
    module = ModuleType("loopx_codex_provider_routing.native")
    observed_calls: list[dict[str, object]] = []

    class Accounts:
        def __init__(self, path):
            assert path == runtime.coordination_runtime_root

        def model_transport(self, **_parameters):
            return None

        def steward_route(
            self, *, codex_home, primary, pool, current, primary_capacity,
            fallback_capacity=None, blocked_primary=None, model=None,
        ):
            observed_calls.append({
                "current": current,
                "primary_capacity": primary_capacity,
                "blocked_primary": blocked_primary,
            })
            if blocked_primary is not None:
                return {"endpoint": "codex", "blocked_primary": blocked_primary}
            if primary_capacity is None:
                return {"endpoint": None, "blocked_primary": blocked_primary}
            if primary_capacity.get("quota_exhausted"):
                return {"endpoint": "codex", "blocked_primary": primary_capacity}
            return {"endpoint": "antigravity", "blocked_primary": None}

    module.NativeAccounts = Accounts
    monkeypatch.setitem(sys.modules, parent.__name__, parent)
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr(runtime, "capabilities", lambda: [
        {"agent_id": "codex", "available": True},
        {"agent_id": "antigravity", "available": True},
    ])

    meta_calls: list[dict[str, object]] = []

    def fake_meta(*, cascade_id, model_id):
        meta_calls.append({"cascade_id": cascade_id, "model_id": model_id})
        return {
            "model_id": model_id,
            "account_ref": "a" * 64,
            "remaining_fraction": 0.85,
            "reset_time": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
            "observed_at": 1767225500.0,
            "quota_exhausted": True,
            "normal_completion": False,
        }

    endpoint_calls: list[dict[str, object]] = []

    def fake_endpoint(*, model_id, reasoning_effort=None):
        endpoint_calls.append({"model_id": model_id, "reasoning_effort": reasoning_effort})
        return {
            "observed_at": 1767225600.0,
            "account_ref": "b" * 64,
            "model_id": model_id,
            "execution_id": "probe-carbon",
            "remaining_fraction": 0.92,
            "reset_time": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
            "quota_exhausted": False,
            "normal_completion": True,
        }

    monkeypatch.setattr(AntigravityAdapter, "metadata_review_capacity", staticmethod(fake_meta))
    monkeypatch.setattr(AntigravityAdapter, "endpoint_model_capacity", staticmethod(fake_endpoint))

    base_session = store.load_session(session["session_id"])

    # 1. Switching back from codex with a stale historical cascade + stale argon block
    # must probe endpoint_model_capacity for gemini-4-carbon-high directly.
    codex_with_stale_ag = {
        **base_session,
        "agent_id": "codex",
        "upstream_thread_id": "codex-thread-1",
        "agent_model_id": "gpt-6.2-sol",
        "agent_reasoning_effort": "xhigh",
        "manager_quota_block": {"model_id": "gemini-4-argon-high", "quota_exhausted": True},
        "upstream_context_history": [{
            "thread_id": "old-ag-cascade",
            "agent_id": "antigravity",
            "agent_model_id": "gemini-4-argon-high",
        }],
    }
    from_codex = manager_session_quota_route(runtime, codex_with_stale_ag)
    assert from_codex is not None
    assert from_codex["allocation"]["executor_endpoint"] == "antigravity"
    assert from_codex["allocation"]["model"] == "gemini-4-carbon-high"
    assert from_codex["blocked_primary"] is None
    assert meta_calls == []
    assert endpoint_calls == [{"model_id": "gemini-4-carbon-high", "reasoning_effort": "high"}]

    # 2. Switching from codex with NO Antigravity history (native is None) also probes Carbon.
    endpoint_calls.clear()
    codex_no_history = {
        **codex_with_stale_ag,
        "manager_quota_block": None,
        "upstream_context_history": [],
    }
    no_history = manager_session_quota_route(runtime, codex_no_history)
    assert no_history is not None
    assert no_history["allocation"]["executor_endpoint"] == "antigravity"
    assert no_history["allocation"]["model"] == "gemini-4-carbon-high"
    assert endpoint_calls == [{"model_id": "gemini-4-carbon-high", "reasoning_effort": "high"}]

    # 3. Same-model active Antigravity session preserves metadata_review_capacity first,
    # falling back to endpoint_model_capacity only when metadata_review_capacity returns None.
    endpoint_calls.clear()
    meta_calls.clear()
    active_carbon = {
        **base_session,
        "agent_id": "antigravity",
        "upstream_thread_id": "active-carbon-cascade",
        "agent_model_id": "gemini-4-carbon-high",
        "manager_quota_block": None,
    }
    active_ag = manager_session_quota_route(runtime, active_carbon)
    assert active_ag is not None
    assert active_ag["allocation"]["executor_endpoint"] == "codex"
    assert meta_calls == [{"cascade_id": "active-carbon-cascade", "model_id": "gemini-4-carbon-high"}]
    assert endpoint_calls == []

    monkeypatch.setattr(AntigravityAdapter, "metadata_review_capacity", staticmethod(lambda **_: None))
    fallback_probe = manager_session_quota_route(runtime, active_carbon)
    assert fallback_probe is not None
    assert fallback_probe["allocation"]["executor_endpoint"] == "antigravity"
    assert endpoint_calls == [{"model_id": "gemini-4-carbon-high", "reasoning_effort": "high"}]


def test_live_carbon_alias_session_reads_configured_effort_quota(conversation, monkeypatch):
    """A live Carbon-medium session configured as the carbon alias must not be judged on Carbon-high."""
    import sys
    from datetime import datetime, timedelta, timezone
    from types import ModuleType
    from loopx.capabilities.native_chat.antigravity_adapter import AntigravityAdapter
    from loopx.capabilities.native_chat.antigravity_discovery import (
        resolve_antigravity_model_placeholder,
    )
    from loopx.chat.manager import manager_session_quota_route

    root, store, runtime, session, _starts = conversation
    configure(
        root,
        model="carbon",
        effort="medium",
        endpoint="antigravity",
        policy="flexible",
        endpoint_models={
            "antigravity": {"model": "carbon", "reasoning_effort": "medium"},
            "codex": {"model": "gpt-6.2-sol", "reasoning_effort": "xhigh"},
        },
    )

    parent = ModuleType("loopx_codex_provider_routing")
    module = ModuleType("loopx_codex_provider_routing.native")
    observed_calls: list[dict[str, object]] = []

    class Accounts:
        def __init__(self, path):
            assert path == runtime.coordination_runtime_root

        def model_transport(self, **_parameters):
            return None

        def steward_route(
            self, *, codex_home, primary, pool, current, primary_capacity,
            fallback_capacity=None, blocked_primary=None, model=None,
        ):
            observed_calls.append({"primary_capacity": primary_capacity})
            if primary_capacity is None:
                return {"endpoint": None, "blocked_primary": blocked_primary}
            if primary_capacity.get("quota_exhausted"):
                return {"endpoint": "codex", "blocked_primary": primary_capacity}
            return {"endpoint": "antigravity", "blocked_primary": None}

    module.NativeAccounts = Accounts
    monkeypatch.setitem(sys.modules, parent.__name__, parent)
    monkeypatch.setitem(sys.modules, module.__name__, module)
    monkeypatch.setattr(runtime, "capabilities", lambda: [
        {"agent_id": "codex", "available": True},
        {"agent_id": "antigravity", "available": True},
    ])

    def fake_meta(*, cascade_id, model_id):
        assert cascade_id == "active-carbon-medium"
        canonical, _ = resolve_antigravity_model_placeholder(model_id)
        exhausted = canonical != "gemini-4-carbon-medium"
        return {
            "model_id": canonical,
            "account_ref": "a" * 64,
            "remaining_fraction": 0.0 if exhausted else 0.81,
            "reset_time": (datetime.now(timezone.utc) + timedelta(days=1)).isoformat(),
            "observed_at": 1767225500.0,
            "quota_exhausted": exhausted,
            "normal_completion": not exhausted,
        }

    monkeypatch.setattr(AntigravityAdapter, "metadata_review_capacity", staticmethod(fake_meta))
    monkeypatch.setattr(
        AntigravityAdapter,
        "endpoint_model_capacity",
        staticmethod(lambda **_: pytest.fail("the live cascade quota must decide this route")),
    )

    live = {
        **store.load_session(session["session_id"]),
        "agent_id": "antigravity",
        "upstream_thread_id": "active-carbon-medium",
        "agent_model_id": "gemini-4-carbon-medium",
        "agent_reasoning_effort": "medium",
        "manager_quota_block": None,
    }
    routed = manager_session_quota_route(runtime, live)
    assert routed is not None
    assert routed["allocation"]["executor_endpoint"] == "antigravity"
    assert routed["allocation"]["model"] == "carbon"
    assert routed["allocation"]["reasoning_effort"] == "medium"
    assert routed["blocked_primary"] is None
    assert observed_calls[-1]["primary_capacity"]["model_id"] == "gemini-4-carbon-medium"
    assert observed_calls[-1]["primary_capacity"]["quota_exhausted"] is False

    explicit_alloc = {
        **routed["allocation"],
        "allocation_reason": "user_explicit",
        "executor_endpoint_source": "explicit_user_intent",
        "executor_endpoint": "codex",
        "configured_endpoint": "codex",
    }
    assert manager_session_quota_route(runtime, {
        **live,
        "steward_context": None,
        "manager_executor_allocation": explicit_alloc,
    }) is None
    bound_routed = manager_session_quota_route(runtime, {
        **live,
        "steward_context": {"kind": "bound_steward", "binding_id": "e" * 24},
        "manager_executor_allocation": explicit_alloc,
    })
    assert bound_routed is not None
    assert bound_routed["allocation"]["executor_endpoint"] == "antigravity"
