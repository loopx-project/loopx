"""Conversation execution admission, durable input, and default-off boundaries."""

import json
from threading import Event
from types import SimpleNamespace

import pytest

from loopx.chat.loopx_mode import TOOL
from loopx.chat.runtime import ChatRuntimeController
from loopx.chat.store import ChatSessionStore
from loopx.control_plane.effect_runtime import EffectRuntimeRejected, effect_runtime_result
from test_chat_project_coordination import project  # noqa: F401


@pytest.fixture
def mode(project, monkeypatch):  # noqa: F811
    root, registry, repo = project
    registry_payload = json.loads(registry.read_text())
    next(goal for goal in registry_payload["goals"] if goal["id"] == "research")[
        "spawn_policy"
    ] = {
        "mode": "multi_subagent",
        "allowed": True,
        "max_children": 2,
        "execution_config": ".loopx/config/delegations.json",
    }
    registry.write_text(json.dumps(registry_payload))
    store = ChatSessionStore(root)
    controller = ChatRuntimeController(
        store=store, codex_bin="codex", registry_path=registry
    )
    session = store.create_session(
        goal_id="research",
        agent_id="codex",
        channel_id="goal.research",
        upstream_thread_id="fixture",
        upstream_mode="chat",
        adapter_kind="codex_app_server",
    )
    config = repo / ".loopx/config/delegations.json"
    config.parent.mkdir(parents=True)
    config.write_text(
        json.dumps(
            {
                "schema_version": "loopx_local_delegation_v0",
                "bindings": [
                    {
                        "id": "review",
                        "agent_id": "reviewer",
                        "todo_id": "review-task",
                        "requesters": ["coordinator"],
                        "workspace": str(repo),
                        "host_args": ["--host", "dsh"],
                        "timeout_seconds": 60,
                        "output_refs": ["output.json"],
                    }
                ],
            }
        )
    )
    settings = {
        "agent_id": "coordinator",
        "token_budget": 10000,
    }
    calls = []

    def submit(**kwargs):
        calls.append(kwargs)
        accepted = store.accept_managed_turn(
            kwargs["session_id"],
            client_turn_id=kwargs["client_turn_id"],
            message=kwargs["message"],
            attachments=kwargs.get("attachments"),
            origin=kwargs.get("origin", "web"),
            loopx_execution=kwargs.get("loopx_execution", False),
            loopx_request=kwargs.get("loopx_request"),
        )
        return accepted.turn, accepted.created

    monkeypatch.setattr(controller, "submit_turn", submit)
    return controller.loopx_mode, session["session_id"], repo, settings, calls


def apply(mode, operation, **body):
    service, sid, repo, _, _ = mode
    return service.apply(
        sid,
        {"operation": operation, "operation_id": "run-1", **body},
        work_dir=repo,
        objective="Verify revised disclosure",
    )


def test_start_is_explicit_and_replays_original_request_even_after_settings_change(
    mode,
):
    service, sid, _, settings, calls = mode
    assert not service.snapshot(sid)["enabled"]
    apply(mode, "configure", settings=settings)
    assert not calls and not service.snapshot(sid)["enabled"]
    first = apply(mode, "start")
    second = apply(mode, "start")
    assert first["turn_id"] == second["turn_id"] and len(calls) == 1
    with pytest.raises(ValueError, match="identity conflict"):
        apply(mode, "resume")
    with pytest.raises(ValueError, match="identity conflict"):
        apply(mode, "start", settings={**settings, "token_budget": 20000})
    with pytest.raises(Exception, match="current conversation turn"):
        apply(mode, "start", operation_id="another-run")
    assert len(calls) == 1


def test_unfinished_goal_pins_identity_and_configuration_digest(mode):
    service, sid, repo, settings, _ = mode
    apply(mode, "configure", settings=settings)
    service.store.update_session(
        sid, native_goal={"status": "paused", "tokensUsed": 400}
    )
    with pytest.raises(ValueError, match="cannot change"):
        apply(mode, "configure", settings={**settings, "agent_id": "reviewer"})
    config = repo / ".loopx/config/delegations.json"
    config.write_text(config.read_text() + "\n")
    with pytest.raises(ValueError, match="bindings changed"):
        apply(mode, "resume", settings=settings)
    with pytest.raises(ValueError, match="invalid LoopX mode settings"):
        apply(mode, "resume", settings={**settings, "config_digest": ""})


def test_goal_registry_is_the_execution_config_owner(mode):
    service, sid, _, settings, _ = mode
    snapshot = service.snapshot(sid)
    assert snapshot["settings"]["execution_config"] == (
        ".loopx/config/delegations.json"
    )
    apply(mode, "configure", settings=settings)
    stored = service.store.load_session(sid)["loopx_mode"]["settings"]
    assert "execution_config" not in stored
    assert stored["execution_config_ref"] == ".loopx/config/delegations.json"

    with pytest.raises(ValueError, match="Goal execution bindings changed"):
        apply(
            mode,
            "configure",
            settings={
                **settings,
                "execution_config": ".loopx/config/other.json",
            },
        )


def test_canonical_stopped_goal_rejects_start_before_turn_creation(mode):
    service, _, _, settings, calls = mode
    registry = service.controller.registry_path
    payload = json.loads(registry.read_text())
    goal = next(item for item in payload["goals"] if item["id"] == "research")
    goal.pop("status", None)
    goal["activation"] = {
        "schema_version": "loopx_goal_activation_v1",
        "state": "stopped",
        "updated_at": "2026-10-06T00:00:00Z",
        "reason": "Owner stopped the Goal.",
    }
    registry.write_text(json.dumps(payload))

    with pytest.raises(EffectRuntimeRejected, match="stopped"):
        apply(mode, "start", settings=settings)

    assert calls == []


def test_unfinished_legacy_session_can_resume_until_goal_config_is_migrated(mode):
    service, sid, repo, settings, calls = mode
    registry = service.controller.registry_path
    payload = json.loads(registry.read_text())
    goal = next(item for item in payload["goals"] if item["id"] == "research")
    goal["spawn_policy"].pop("execution_config")
    registry.write_text(json.dumps(payload))
    service.store.update_session(
        sid,
        native_goal={"status": "paused", "tokensUsed": 10},
        loopx_mode={
            "enabled": True,
            "paused": True,
            "settings": {
                **settings,
                "execution_config": ".loopx/config/delegations.json",
            },
        },
    )

    assert service.snapshot(sid)["settings"]["execution_config"] == (
        ".loopx/config/delegations.json"
    )
    result = apply(mode, "resume")
    assert result["turn_id"]
    assert len(calls) == 1
    stored = service.store.load_session(sid)["loopx_mode"]["settings"]
    assert "execution_config" not in stored
    assert stored["execution_config_ref"] == ".loopx/config/delegations.json"


def test_completed_legacy_session_requires_goal_owned_execution_config(mode):
    service, sid, _, settings, _ = mode
    registry = service.controller.registry_path
    payload = json.loads(registry.read_text())
    goal = next(item for item in payload["goals"] if item["id"] == "research")
    goal["spawn_policy"].pop("execution_config")
    registry.write_text(json.dumps(payload))
    service.store.update_session(
        sid,
        native_goal={"status": "complete", "tokensUsed": 10},
        loopx_mode={
            "enabled": True,
            "paused": True,
            "settings": {
                **settings,
                "execution_config": ".loopx/config/delegations.json",
            },
        },
    )

    assert service.snapshot(sid)["settings"]["execution_config"] is None
    with pytest.raises(ValueError, match="Goal sub-agent settings"):
        apply(mode, "start")


@pytest.mark.parametrize(
    "field,value",
    [
        ("channel_id", "manager"),
        ("channel_id", "task.research"),
        ("session_mode", "attached_host"),
        ("agent_id", "dsh"),
        ("origin", "external"),
    ],
)
def test_typed_admission_rejects_non_owner_goal_execution(field, value):
    session = {
        "channel_id": "goal.research",
        "goal_id": "research",
        "agent_id": "codex",
        field: value,
    }
    with pytest.raises(Exception):
        effect_runtime_result(
            "collaboration.chat_mode",
            {"session": session, "operation": "exit", "origin": "web", "settings": {}},
        )


def _apply_corrected_message(mode, *, operation_id, delivery_mode, message):
    return apply(
        mode,
        "message",
        operation_id=operation_id,
        delivery_mode=delivery_mode,
        message=message,
    )


def test_queue_inbox_are_durable_distinct_and_steer_failure_is_not_downgraded(
    mode, monkeypatch
):
    service, sid, _, settings, _ = mode
    apply(mode, "start", settings=settings)
    for delivery in ("queue", "inbox"):
        _apply_corrected_message(mode, operation_id=delivery, delivery_mode=delivery, message="Use the corrected filing")
        _apply_corrected_message(mode, operation_id=delivery, delivery_mode=delivery, message="Use the corrected filing")
    assert len(service.store.loopx_ingress(sid)) == 2
    assert (
        len(
            [
                m
                for m in service.store.messages(sid)
                if m.get("origin", "").startswith("loopx_")
            ]
        )
        == 2
    )
    with pytest.raises(ValueError):
        _apply_corrected_message(mode, operation_id="queue", delivery_mode="queue", message="Changed content")
    calls = []
    adapter = SimpleNamespace(
        session=SimpleNamespace(steer=lambda message, **kw: calls.append((message, kw)))
    )
    service.deliver_queue(sid, adapter, "next-native-turn")
    assert len(calls) == 1 and calls[0][1] == {"expected_turn_id": "next-native-turn"}
    assert {r["mode"]: r["status"] for r in service.store.loopx_ingress(sid)} == {
        "loopx_queue": "delivered",
        "loopx_inbox": "pending",
    }
    service.deliver_queue(sid, adapter, "later-native-turn")
    assert len(calls) == 1

    admitted_turn = service.store.load_session(sid)["active_turn_id"]

    def rejected(**kwargs):
        assert kwargs["expected_turn_id"] == admitted_turn
        raise RuntimeError("provider rejected steer")

    monkeypatch.setattr(service.controller, "steer_active_turn", rejected)
    with pytest.raises(RuntimeError, match="provider rejected"):
        _apply_corrected_message(mode, operation_id="steer", delivery_mode="steer", message="Correction")
    assert len(service.store.loopx_ingress(sid)) == 2


def test_retained_ingress_is_read_and_drained_in_utc_order(mode, monkeypatch):
    service, sid, _, _, _ = mode
    receipts = [
        ("earlier-z", "2026-02-03T10:00:00Z", "loopx_queue"),
        ("later", "2026-02-03T10:00:00.000001Z", "loopx_queue"),
        ("equal-offset", "2026-02-03T18:00:00+08:00", "loopx_queue"),
        ("earlier-a", "2026-02-03T10:00:00Z", "loopx_queue"),
        ("inbox", "2026-02-03T10:00:00.000002Z", "loopx_inbox"),
        ("live", "2026-02-03T10:00:00.000003Z", "live_steering"),
    ]
    for ingress_id, created_at, ingress_mode in receipts:
        service.store.create_ingress_receipt(
            sid, client_ingress_id=ingress_id, mode=ingress_mode, message=ingress_id
        )
        receipt_path = service.store._ingress_path(sid, ingress_id)
        payload = json.loads(receipt_path.read_text(encoding="utf-8"))
        payload["created_at"] = created_at
        receipt_path.write_text(json.dumps(payload), encoding="utf-8")

    queue_order = ["earlier-a", "earlier-z", "equal-offset", "later"]
    assert [row["client_ingress_id"] for row in service.snapshot(sid)["ingress"]] == [
        *queue_order, "inbox"
    ]

    delivered_batches = []

    def capture_steer(message, *, expected_turn_id):
        delivered_batches.append((expected_turn_id, json.loads(message.split("\n", 1)[1])))

    adapter = SimpleNamespace(session=SimpleNamespace(steer=capture_steer))
    service.deliver_queue(sid, adapter, "fixture-turn")
    service.deliver_queue(sid, adapter, "next-fixture-turn")

    assert delivered_batches == [("fixture-turn", queue_order)]
    assert {row["client_ingress_id"]: row["status"] for row in service.store.loopx_ingress(sid)} == {
        **dict.fromkeys(queue_order, "delivered"),
        "inbox": "pending",
    }


def test_uncertain_queue_is_not_replayed(mode):
    service, sid, _, settings, _ = mode
    apply(mode, "start", settings=settings)
    apply(
        mode, "message", operation_id="q", delivery_mode="queue", message="Correction"
    )

    def lost(*_, **__):
        raise TimeoutError("lost acknowledgement")

    adapter = SimpleNamespace(session=SimpleNamespace(steer=lost))
    with pytest.raises(TimeoutError):
        service.deliver_queue(sid, adapter, "next-turn")
    assert service.store.loopx_ingress(sid)[0]["status"] == "uncertain"
    service.deliver_queue(sid, adapter, "later-turn")


def test_pause_fences_dispatch_and_does_not_cancel_members(mode, monkeypatch):
    service, sid, _, settings, _ = mode
    started = apply(mode, "start", settings=settings)
    stopped = Event()
    adapter = SimpleNamespace(
        goal_driver=SimpleNamespace(stopped=stopped), session=SimpleNamespace()
    )
    lock = service.prepare(
        sid, started["turn_id"], adapter, lambda *a: {"read": True}, lambda *a: None
    )
    try:
        assert (
            adapter.session.read_tool_handler(TOOL["name"], {"action": "bindings"})[
                "bindings"
            ][0]["id"]
            == "review"
        )
        inventory = adapter.session.read_tool_handler(TOOL["name"], {"action": "operations"})
        assert inventory["ok"] and inventory["items"] == []
        assert inventory["page_readback_complete"] and not inventory["has_more"]
        assert inventory["projection_envelope"]["fresh"] and inventory["projection_envelope"]["complete"]
        invalid = adapter.session.read_tool_handler(TOOL["name"], {"action": "operations", "operation_id": "one"})
        assert invalid["error"] == "collaboration_request_rejected"

        from loopx.collaboration_mcp import Delegations
        decisions = []
        def adopt(bound, operation, consumer):
            decisions.append((bound.agent_id, operation, consumer))
            return {"adoptions": []}
        monkeypatch.setattr(Delegations, "adopt_result", adopt)
        handler = adapter.session.read_tool_handler
        assert handler(TOOL["name"], {"action": "adopt", "operation_id": "source",
                                      "consumer_operation_id": "consumer"})["ok"]
        assert decisions == [(settings["agent_id"], "source", "consumer")]
        assert handler(TOOL["name"], {"action": "adopt", "operation_id": "source",
                                     "consumer_operation_id": "consumer", "binding_id": "other"})["error"] == "collaboration_request_rejected"

        revalidations = []
        def revalidate(bound, operation):
            revalidations.append((bound.agent_id, operation))
            return {"operation_id": operation}
        monkeypatch.setattr(Delegations, "revalidate", revalidate)
        assert handler(TOOL["name"], {"action": "revalidate", "operation_id": "original"})["ok"]
        assert revalidations == [(settings["agent_id"], "original")]
        assert handler(TOOL["name"], {"action": "revalidate", "operation_id": "original",
                                     "binding_id": "other"})["error"] == "collaboration_request_rejected"

        # Pause persists before attempting potentially slow provider interruption.
        def interrupt(**_):
            assert service.store.load_session(sid)["loopx_mode"]["paused"]
            assert (
                adapter.session.read_tool_handler(TOOL["name"], {"action": "start"})[
                    "error"
                ]
                == "conversation_execution_inactive"
            )

        monkeypatch.setattr(service.controller, "interrupt_turn", interrupt)
        apply(mode, "pause")
        assert adapter.session.read_tool_handler(TOOL["name"], {"action": "operations"})["error"] == "conversation_execution_inactive"
        assert handler(TOOL["name"], {"action": "adopt", "operation_id": "source",
                                     "consumer_operation_id": "consumer"})["error"] == "conversation_execution_inactive"
        assert len(decisions) == 1
        assert handler(TOOL["name"], {"action": "revalidate", "operation_id": "original"})["error"] == "conversation_execution_inactive"
        assert len(revalidations) == 1
        with pytest.raises(Exception, match="active conversation execution"):
            apply(mode, "message", delivery_mode="queue", message="After pause")
        assert adapter.session.read_tool_handler("loopx_context_read", {}) == {
            "read": True
        }
    finally:
        lock.__exit__(None, None, None)


def test_sender_cannot_drive_two_conversations_concurrently(mode):
    service, sid, _, settings, _ = mode
    started = apply(mode, "start", settings=settings)
    adapter = SimpleNamespace(
        goal_driver=SimpleNamespace(stopped=Event()), session=SimpleNamespace()
    )
    lock = service.prepare(
        sid, started["turn_id"], adapter, lambda *a: {}, lambda *a: None
    )
    try:
        with pytest.raises(Exception):
            service.prepare(
                sid, started["turn_id"], adapter, lambda *a: {}, lambda *a: None
            )
    finally:
        lock.__exit__(None, None, None)


def test_real_runtime_upgrades_idle_tools_preserves_history_and_completes(
    mode, monkeypatch
):
    from loopx.chat.runtime import CodexAppServerAdapter
    from test_chat_codex_goal import Host, begin, complete, end

    service, sid, repo, settings, _ = mode
    controller = service.controller
    monkeypatch.setattr(
        controller, "submit_turn", ChatRuntimeController.submit_turn.__get__(controller)
    )
    old = Host(repo, monkeypatch)
    old.session.model = "fixture-model"
    old.session.reasoning_effort = "high"
    controller.adapters[sid] = CodexAppServerAdapter(old.session)
    observed = []

    def read_bindings(host):
        observed.append(
            host.session.read_tool_handler(TOOL["name"], {"action": "bindings"})
        )
        return complete(host)

    new = Host(
        repo,
        monkeypatch,
        events=[begin("native-one"), read_bindings, end("native-one")],
    )
    calls = []

    def start(**kwargs):
        calls.append(kwargs)
        return CodexAppServerAdapter(new.session)

    monkeypatch.setattr(controller, "_start_adapter", start)
    service.store.append_message(
        sid, role="user", text="Retain the original research constraints"
    )
    try:
        response = apply(mode, "start", settings=settings)
        done = controller.wait_for_turn(
            session_id=sid, turn_id=response["turn_id"], timeout_sec=30
        )
        assert done["status"] == "completed", done
        assert (
            observed[0]["ok"] and observed[0]["bindings"][0]["agent_id"] == "reviewer"
        )
        assert calls[0]["loopx_tools"] is True
        assert calls[0]["executor_model"] == {
            "model": "fixture-model",
            "reasoning_effort": "high",
        }
        assert calls[0]["history"] == [
            {"role": "user", "content": "Retain the original research constraints"}
        ]
        assert old.closed and service.snapshot(sid)["native"]["status"] == "complete"
        assert service.store.load_session(sid)["loopx_tools"] is True
        apply(mode, "exit")
        assert not service.snapshot(sid)["enabled"]
    finally:
        controller.close()


@pytest.mark.parametrize("effort", ["high", None])
def test_squad_pairing_uses_only_the_observed_turn_settings(mode, monkeypatch, effort):
    from loopx.chat.runtime import CodexAppServerAdapter
    from test_chat_codex_goal import Host, begin, complete, end

    service, sid, repo, settings, _ = mode
    controller = service.controller
    monkeypatch.setattr(
        controller, "submit_turn", ChatRuntimeController.submit_turn.__get__(controller)
    )
    host = Host(repo, monkeypatch, events=[begin("native-one"), complete, end("native-one")])
    host.session.resolved_model = "observed-a"
    host.session.resolved_reasoning_effort = effort
    monkeypatch.setattr(controller, "_start_adapter", lambda **kw: CodexAppServerAdapter(host.session))

    def report():
        return service.apply(sid, {"operation": "squad_performance"}, work_dir=repo, objective="")["runs"][0]

    try:
        apply(mode, "configure", settings=settings)
        (squad,) = service.apply(sid, {
            "operation": "save_squad", "name": "QA",
            "members": [{"agent_id": "reviewer", "role": "QA", "lesson": "Test boundaries"}],
        }, work_dir=repo, objective="")["squads"]
        response = apply(mode, "start", settings=settings, squad_id=squad["id"])
        done = controller.wait_for_turn(session_id=sid, turn_id=response["turn_id"], timeout_sec=30)
        assert done["status"] == "completed", done
        before = report()
        service.store.update_session(sid, agent_model_id="other-b", agent_reasoning_effort="low")
        after = report()
        assert before["id"] == after["id"]
        assert before["basis"] == after["basis"]
        assert bool(after["basis"]) == bool(effort)
    finally:
        controller.close()


def test_tool_upgrade_never_replaces_unfinished_native_goal(mode, monkeypatch):
    from loopx.chat.runtime import CodexAppServerAdapter
    from test_chat_codex_goal import Host, native_goal

    service, sid, repo, settings, _ = mode
    controller = service.controller
    monkeypatch.setattr(
        controller, "submit_turn", ChatRuntimeController.submit_turn.__get__(controller)
    )
    host = Host(repo, monkeypatch, goal=native_goal("paused"))
    controller.adapters[sid] = CodexAppServerAdapter(host.session)
    monkeypatch.setattr(
        controller,
        "_start_adapter",
        lambda **kw: pytest.fail("must preserve unfinished thread"),
    )
    with pytest.raises(ValueError, match="unfinished"):
        apply(mode, "start", settings=settings)
    assert not host.closed and not service.snapshot(sid)["enabled"]


def test_pause_cannot_enable_mode_and_ordinary_turn_is_not_execution(mode):
    service, sid, _, settings, _ = mode
    with pytest.raises(Exception, match="pause requires enabled"):
        apply(mode, "pause")
    assert not service.snapshot(sid)["enabled"]
    service.store.update_session(
        sid, loopx_mode={"enabled": True, "paused": True, "settings": settings}
    )
    ordinary, _ = service.store.create_turn(
        sid, client_turn_id="ordinary", message="Explain this finding"
    )
    snapshot = service.snapshot(sid)
    assert snapshot["conversation_busy"] and snapshot["active_turn_id"] is None
    with pytest.raises(Exception):
        apply(mode, "resume")
    assert service.store.load_turn(sid, ordinary["turn_id"])["status"] == "queued"


@pytest.mark.parametrize("enabled", [False, True])
def test_preparation_is_advertised_only_in_explicit_loopx_toolset(mode, monkeypatch, enabled):
    from loopx.chat.runtime import CodexAppServerAdapter

    service, sid, repo, _, _ = mode
    captured, adapter = [], object()
    monkeypatch.setattr(CodexAppServerAdapter, "start", lambda **kw: captured.append(kw) or adapter)
    assert service.controller._start_adapter(agent_id="codex", work_dir=repo,
        goal_id="research", objective="Check the delivery", project_coordination=True,
        loopx_tools=enabled) is adapter
    tools = {tool["name"]: tool for tool in captured[0]["dynamic_tools"]}
    assert "loopx_context_read" in tools
    assert (TOOL["name"] in tools) is enabled
    if enabled:
        schema = tools[TOOL["name"]]["inputSchema"]
        assert "prepare_check" in schema["properties"]["action"]["enum"]
        assert "document" in schema["properties"]
        assert not {"goal_id", "agent_id", "runtime_root"} & schema["properties"].keys()
    assert not service.snapshot(sid)["enabled"]


def test_owner_team_readback_is_configured_scoped_and_does_not_start_a_turn(mode):
    service, sid, _, settings, calls = mode
    with pytest.raises(ValueError):
        service.read_team(sid, {"operation": "operations"})
    apply(mode, "configure", settings=settings)
    before = service.store.load_session(sid)
    result = service.read_team(sid, {"operation": "operations"})
    assert result["items"] == [] and result["page_readback_complete"]
    assert result["projection_envelope"]["coverage"]["scope"] == "requester_page"
    assert service.store.load_session(sid) == before
    assert calls == []
    with pytest.raises(ValueError, match="invalid team readback"):
        service.read_team(sid, {"operation": "operations", "agent_id": "other"})


def test_each_owner_inspect_request_keeps_fresh_transport(mode, monkeypatch):
    from loopx.collaboration_mcp import Delegations
    from loopx.control_plane.collaboration.delegation_preview_transport import DelegationPreviewTransport

    service, sid, _, settings, calls = mode
    apply(mode, "configure", settings=settings)
    before = service.store.load_session(sid)
    observed = []

    def no_supervisor(*args, **kwargs):
        raise AssertionError("single-use Goal Chat started preview reuse")

    # The fixture lacks a qualified Turn: retain the real constructor and
    # request/configuration admission, but probe its selected IO at inspect.
    def inspect(runner, binding_id):
        assert binding_id == "review"
        assert runner._preview_transport is None
        observed.append(runner)
        return {"read_only": True}

    monkeypatch.setattr(DelegationPreviewTransport, "__init__", no_supervisor)
    monkeypatch.setattr(Delegations, "inspect", inspect)
    for _ in range(2):
        assert service.read_team(sid, {"operation": "inspect", "binding_id": "review"}) == {
            "ok": True, "read_only": True,
        }
    assert len(observed) == 2 and observed[0] is not observed[1]
    assert service.store.load_session(sid) == before and calls == []


def test_squad_is_explicit_bound_and_replay_uses_the_reviewed_snapshot(mode):
    from loopx.chat.loopx_mode import execution_guidance

    service, sid, _, settings, calls = mode
    apply(mode, "configure", settings=settings)
    member = {"agent_id": "reviewer", "role": "Independent check", "lesson": "Test both boundaries"}
    save = {"operation": "save_squad", "name": "Release", "members": [member]}
    def templates(**body):
        return service.apply(sid, body, work_dir=None, objective="unused")["squads"]

    assert templates(operation="list_squads") == []
    saved, = templates(**save)
    assert templates(**save) == [saved]
    assert templates(operation="list_squads") == [saved]
    assert not calls and saved["coordinator"] == "coordinator"
    assert set(saved) == {"id", "name", "source_goal", "coordinator", "budget", "members"}
    for patch in ({"agent_id": "wrong"}, {"workspace": "/forbidden"}, {"lesson": "x" * 601}):
        with pytest.raises(ValueError):
            templates(**{**save, "members": [{**member, **patch}]})
    with pytest.raises(ValueError):
        apply(mode, "start", squad_id="missing")
    with pytest.raises(ValueError):
        apply(mode, "resume", squad_id=saved["id"])
    first = apply(mode, "start", squad_id=saved["id"])
    assert len(calls) == 1
    assert first["squad_id"] == saved["id"]
    assert first["squad_name"] == "Release"
    request = calls[0]["loopx_request"]
    assert request["squad"] == saved
    assert "Test both boundaries" in execution_guidance({"loopx_request":request})
    assert "Test both boundaries" not in execution_guidance(None)
    assert "Test both boundaries" not in calls[0]["message"]
    assert templates(operation="delete_squad", squad_id=saved["id"]) == []
    assert apply(mode, "start", squad_id=saved["id"])["turn_id"] == first["turn_id"]
    with pytest.raises(ValueError, match="identity conflict"):
        apply(mode, "start")
    assert len(calls) == 1


def test_squad_does_not_follow_changed_goal_bindings(mode):
    service, sid, repo, settings, calls = mode
    apply(mode, "configure", settings=settings)
    saved, = service.apply(sid, {"operation": "save_squad", "name": "Checks",
        "members": [{"agent_id":"reviewer", "role":"Check", "lesson":""}]},
        work_dir=repo, objective="")["squads"]
    config = repo / ".loopx/config/delegations.json"
    new_config = json.loads(config.read_text())
    new_config["bindings"][0]["todo_id"] = "updated-review"
    config.write_text(json.dumps(new_config))
    with pytest.raises(ValueError, match="bindings changed"):
        apply(mode, "start", squad_id=saved["id"])
    assert service.snapshot(sid)["members"][0]["todo_id"] == "review-task"
    checked = apply(mode, "configure", settings=settings)
    assert checked["members"][0]["todo_id"] == "updated-review"
    assert not calls
    first = apply(mode, "start", squad_id=saved["id"])
    assert apply(mode, "start", squad_id=saved["id"])["turn_id"] == first["turn_id"]
    assert len(calls) == 1


def test_paused_method_is_omitted_only_from_new_starts_and_restores_without_rewriting_history(mode):
    service, sid, repo, settings, calls = mode
    apply(mode, "configure", settings=settings)

    def library(action, **kw):
        return service.apply(sid, {"operation":action, **kw}, work_dir=repo, objective="unused")["squads"]

    member = {"agent_id":"reviewer", "role":"QA", "lesson":"Take a midpoint"}
    saved, = library("save_squad", name="QA", members=[member])
    command = {"squad_id":saved["id"], "agent_id":"reviewer"}
    with pytest.raises(ValueError):
        library("set_lesson_paused", **command, paused="yes")
    with pytest.raises(ValueError):
        library("set_lesson_paused", **{**command, "agent_id":"unknown"}, paused=True)
    paused, = library("set_lesson_paused", **command, paused=True)
    assert paused["paused_agents"] == ["reviewer"]
    assert paused["id"] == saved["id"] and paused["members"] == saved["members"]
    assert library("set_lesson_paused", **command, paused=True) == [paused]
    with pytest.raises(ValueError, match="lesson selection"):
        apply(mode,"start",squad_id=saved["id"])
    assert not calls
    updated, original = library("save_squad", name="QA", members=[{**member, "lesson":"Use a new method"}])
    assert not updated.get("paused_agents") and original == paused
    first = apply(mode,"start",squad_id=saved["id"],paused_agents=["reviewer"])
    snapshot = calls[0]["loopx_request"]["squad"]
    assert snapshot["members"] == [{**member, "lesson":""}]
    assert library("set_lesson_paused", **command, paused=False)[1] == saved
    assert apply(mode,"start",squad_id=saved["id"],paused_agents=["reviewer"])["turn_id"] == first["turn_id"]
    with pytest.raises(ValueError, match="identity conflict"):
        apply(mode,"start",squad_id=saved["id"])
    assert snapshot["members"][0]["lesson"] == "" and len(calls) == 1


def test_existing_library_keeps_its_revision_and_paused_lesson_after_core_cutover(mode):
    """A pre-cutover record must not need a rewrite or acquire a fresh lesson id."""
    import hashlib

    service, sid, repo, settings, _ = mode
    apply(mode, "configure", settings=settings)
    member = {"agent_id": "reviewer", "role": "复核", "lesson": "先核验边界 🧪"}
    fields = {"name": "回归", "source_goal": "before", "coordinator": settings["agent_id"],
              "budget": settings["token_budget"], "members": [member]}

    def legacy_id(value):
        return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()

    item = {"id": legacy_id(fields), **fields}
    path = service.store.root / "steward-squads.json"
    record = {"version": 2, "items": [item], "paused": [legacy_id([fields["name"], member])]}
    original = json.dumps(record)
    path.write_text(original)

    def read(**data):
        return service.apply(sid, data, work_dir=repo, objective="")["squads"]

    assert read(operation="list_squads") == [{**item, "paused_agents": ["reviewer"]}]
    assert path.read_text() == original
    assert read(operation="set_lesson_paused", squad_id=item["id"], agent_id="reviewer", paused=False) == [item]
    assert json.loads(path.read_text()) == {"version": 1, "items": [item]}
    item["members"][0]["lesson"] = "unreviewed"
    path.write_text(json.dumps(record))
    with pytest.raises(ValueError, match="invalid squad revision"):
        read(operation="list_squads")
