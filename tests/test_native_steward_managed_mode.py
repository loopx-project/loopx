"""Real native File/SQLite creation behind the original private conversation.

Only the existing synthetic model/provider are fake. These tests do not launch
or qualify a scheduled report, and never migrate an active user's Goal.
"""
import json

import pytest

from test_native_steward_private import steward as steward_fixture, finish
from loopx.capabilities.machine_configuration.builtins import build_builtin_machine_configuration_registry
from loopx.capabilities.machine_configuration.store import configure_machine_configuration
from loopx.control_plane.todos.list_readback import list_goal_todos
from tests.control_plane.canonical_authority_fixture import managed_module_sqlite_runtime

steward = steward_fixture


@pytest.fixture(autouse=True, scope="module")
def _module_sqlite_runtime(tmp_path_factory):
    with managed_module_sqlite_runtime(tmp_path_factory, prefix="native-steward-managed-"):
        yield


def original(steward):
    store, runtime, provider, transport, binding, capture, _ = steward
    text = "Retain this original private conversation and its unfinished work."
    transport.admit("steward-app", provider.event("steward-app", "original", text))
    row = next(item for item in transport.core.pending() if item["message"] == text)
    assert finish(runtime, row)["status"] == "completed"
    return row["session_id"], transport.managed_steward


def retain_codex_fallback(store, runtime, sid):
    """Seed trusted allocation metadata only in disposable native/HTTP fixtures."""
    from loopx.chat.manager import manager_executor_allocation

    session = store.load_session(sid)
    assert session["agent_id"] == session["executor_endpoint_id"] == "codex"
    allocation = session.get("manager_executor_allocation") or manager_executor_allocation(runtime, environ={})
    store.update_session(sid, manager_executor_allocation={**allocation,
        "selection_policy": "flexible", "configured_endpoint": "antigravity",
        "executor_endpoint": "codex", "eligible_endpoints": ["antigravity", "codex"],
        "allocation_reason": "flexible_availability_fallback"},
        upstream_context_history=[*(session.get("upstream_context_history") or []),
            {"agent_id": "antigravity", "thread_id": "original-native-thread",
                "manager_context_version": None, "agent_model_id": "gemini-4-argon-high"}])
    return allocation


def storage(runtime, provider):
    args = {"runtime_root": runtime.coordination_runtime_root,
        "registry": build_builtin_machine_configuration_registry(),
        "configuration": {"schema_version": "loopx_machine_configuration_v0", "namespaces": {
            "goal_storage": {"schema_version": "loopx_goal_storage_defaults_v1",
                "new_goal_provider": provider, "canonical_creation": True, "new_goal_handoff_mode": "hard_lease"}}}}
    plan = configure_machine_configuration(**args, execute=False)
    configured = configure_machine_configuration(**args, execute=True, expected_plan_revision=plan["plan_revision"])
    assert configured["readback_verified"]


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_native_preparation_preserves_original_and_creates_one_real_actor(steward, provider):
    store, runtime, _, transport, binding, capture, _ = steward
    sid, service = original(steward)
    storage(runtime, provider)
    before_session = store.load_session(sid)
    before_history, before_calls = store.messages(sid), capture.read_bytes()
    before_registry = runtime.registry_path.read_bytes()
    preview = service.prepare(binding["binding_id"], session_id=sid)
    assert not preview["applied"]
    assert runtime.registry_path.read_bytes() == before_registry
    assert capture.read_bytes() == before_calls
    applied = service.prepare(binding["binding_id"], session_id=sid,
        expected_plan_id=preview["plan"]["plan_id"], execute=True)
    actor = applied["actor"]
    assert applied["applied"] and not applied["scheduling_enabled"] and not applied["model_invoked"]
    assert actor["session_id"] == sid and actor["agent_id"] == "steward"
    assert store.load_session(sid) == before_session
    assert store.messages(sid) == before_history and capture.read_bytes() == before_calls
    goals = json.loads(runtime.registry_path.read_text())["goals"]
    assert len(goals) == 1 and goals[0]["id"] == actor["goal_id"]
    assert goals[0]["repo"] != before_session["steward_context"]["workspace_path"]
    todos = list_goal_todos(registry_path=runtime.registry_path, goal_id=actor["goal_id"],
        agent_id="steward", role="agent", runtime_root_arg=str(runtime.coordination_runtime_root))
    assert todos["ok"] and todos["authority_read"]["source_authority"] == f"{provider}_v0"
    assert todos["todo_count"] == 0
    replay = service.prepare(binding["binding_id"], session_id=sid,
        expected_plan_id=preview["plan"]["plan_id"], execute=True)
    assert replay["idempotent"] and replay["actor"] == actor
    assert capture.read_bytes() == before_calls
    assert service.health(binding["binding_id"])["prepared"] is True
    # Changing only the existing portfolio scope must not detach the actor.
    transport.bindings.configure(transport_ref="steward-app", project_ref=binding["project_ref"],
        executor_endpoint_id="codex", context_kind="steward", goal_scope="selected")
    assert transport.bindings.read()["bindings"][-1]["managed_actor"] == actor


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_retained_actor_on_another_executor_does_not_block_captured_project_work(steward, monkeypatch, provider):
    store, runtime, external, transport, binding, capture, _ = steward
    sid, service = original(steward)
    storage(runtime, provider)
    preview = service.prepare(binding["binding_id"], session_id=sid)
    actor = service.prepare(binding["binding_id"], session_id=sid,
        expected_plan_id=preview["plan"]["plan_id"], execute=True)["actor"]
    event = external.event("notes-app", "captured-project-work", "Explain this project")
    admit = transport.core.admit

    def unavailable(**_kwargs):
        raise OSError("source captured before Core admission")

    monkeypatch.setattr(transport.core, "admit", unavailable)
    with pytest.raises(OSError, match="before Core admission"):
        transport.admit("notes-app", event)
    monkeypatch.setattr(transport.core, "admit", admit)
    path = next(path for path in transport.root.glob("*.json")
                if json.loads(path.read_text())["event"]["message_id"] == event["message_id"])
    assert json.loads(path.read_text())["status"] == "captured"
    # A persisted executor selection retains the previously prepared identity.
    # This compatibility fixture is isolated from all real bindings and Goals.
    current = transport.bindings.read()
    selected = next(row for row in current["bindings"] if row["binding_id"] == binding["binding_id"])
    selected["executor_endpoint_id"] = "antigravity"
    transport.bindings.path.write_text(json.dumps(current))
    before = capture.read_bytes()
    transport.reconcile_request(path)
    row = transport.core.read_request(json.loads(path.read_text())["request_ref"])
    assert row["status"] == "accepted"
    result = finish(runtime, row)
    assert result["status"] == "completed"
    transport.reconcile()
    delivered = json.loads(path.read_text())
    assert delivered["status"] == "delivered" and delivered["deliveries"]["terminal"]["verified"]
    reply = external.messages[delivered["deliveries"]["terminal"]["attempt"]["message_ref"]]
    assert reply["chat_id"] == event["chat_id"]
    assert [message["text"] for message in store.messages(row["session_id"]) if message["role"] == "user"] == [event["content"]]
    packets = [json.loads(line) for line in capture.read_bytes()[len(before):].splitlines()]
    assert sum(packet["method"] == "turn/start" for packet in packets) == 1
    assert transport.reconcile() == 0
    transport.ingress.observe()
    assert transport.ingress.health(binding["binding_id"])["status"] == "verified"
    assert next(item for item in transport.bindings.read()["bindings"]
                if item["binding_id"] == binding["binding_id"])["managed_actor"] == actor
    before_prepare = capture.read_bytes(), runtime.registry_path.read_bytes()
    with pytest.raises(ValueError):
        service.prepare(binding["binding_id"], session_id=sid)
    assert (capture.read_bytes(), runtime.registry_path.read_bytes()) == before_prepare


@pytest.mark.parametrize("fault", ["queued", "provider", "stale_preview", "foreign_session"])
def test_rejected_preparation_has_no_native_goal_or_model_effect(steward, fault):
    store, runtime, provider, _, binding, capture, _ = steward
    sid, service = original(steward)
    preview = service.prepare(binding["binding_id"], session_id=sid)
    if fault == "queued":
        store.create_queued_turn(sid, client_turn_id="owner-followup", message="Keep my request first", origin="web")
    elif fault == "provider":
        provider.owner_ready = False
    elif fault == "foreign_session":
        sid = "0" * 32
    before_registry, before_calls = runtime.registry_path.read_bytes(), capture.read_bytes()
    with pytest.raises((ValueError, KeyError)):
        service.prepare(binding["binding_id"], session_id=sid, execute=True,
            expected_plan_id="wrong" if fault == "stale_preview" else preview["plan"]["plan_id"])
    assert runtime.registry_path.read_bytes() == before_registry
    assert capture.read_bytes() == before_calls
    assert service.health(binding["binding_id"])["prepared"] is False


def test_preparation_recovers_native_creation_after_registration_loses_response(steward, monkeypatch):
    _, runtime, _, _, binding, capture, _ = steward
    sid, service = original(steward)
    storage(runtime, "sqlite")
    preview = service.prepare(binding["binding_id"], session_id=sid)
    before = capture.read_bytes()
    import loopx.configure_goal as module
    configure = module.configure_goal

    def fail_registration(**kwargs):
        raise OSError("registration response lost")

    monkeypatch.setattr(module, "configure_goal", fail_registration)
    with pytest.raises(OSError, match="response lost"):
        service.prepare(binding["binding_id"], session_id=sid,
            expected_plan_id=preview["plan"]["plan_id"], execute=True)
    first = json.loads(runtime.registry_path.read_text())["goals"]
    assert len(first) == 1
    monkeypatch.setattr(module, "configure_goal", configure)
    recovered = service.prepare(binding["binding_id"], session_id=sid,
        expected_plan_id=preview["plan"]["plan_id"], execute=True)
    assert recovered["actor"]["goal_instance_id"] == first[0].get("goal_instance_id")
    assert len(json.loads(runtime.registry_path.read_text())["goals"]) == 1
    assert capture.read_bytes() == before


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_http_preparation_requires_current_preview_and_reads_original_binding(steward, provider):
    import http.client
    import threading
    from types import SimpleNamespace
    from loopx.chat.server import ChatHTTPServer, ChatRequestHandler

    store, runtime, _, transport, binding, capture, _ = steward
    sid, _ = original(steward)
    storage(runtime, provider)
    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.chat_store, server.runtime_controller = store, runtime
    server.registry_path, server.runtime_root_override = runtime.registry_path, store.root.parent
    server.lark_private_conversations = transport
    server.lark_goal_topic_runtime = SimpleNamespace(health_snapshot=lambda: {}, close=lambda: None)
    server.verbose = False
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def request(path, body=None, origin=None):
        connection = http.client.HTTPConnection(*server.server_address, timeout=20)
        try:
            headers = {"Content-Type": "application/json"}
            if origin:
                headers["Origin"] = origin
            connection.request("GET" if body is None else "POST", path,
                None if body is None else json.dumps(body), headers=headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    base = "/api/chat/lark/private-conversations"
    route = base + "/managed-steward"
    before_history, before_calls = store.messages(sid), capture.read_bytes()
    try:
        assert request(route, {"binding_id": binding["binding_id"]}, "https://foreign.example")[0] == 403
        assert request(route, {"binding_id": binding["binding_id"], "goal_id": "borrowed-project"})[0] == 409
        code, preview = request(route, {"binding_id": binding["binding_id"], "execute": False})
        assert code == 200 and not preview["applied"]
        assert not json.loads(runtime.registry_path.read_text())["goals"]
        # Changing the existing scope is a real source revision, not a forged
        # expected digest. A stale preview must not create a Goal or model.
        transport.bindings.configure(transport_ref="steward-app", project_ref=binding["project_ref"],
            executor_endpoint_id="codex", context_kind="steward", goal_scope="selected")
        body = {"binding_id": binding["binding_id"], "execute": True,
            "session_id": sid, "plan_id": preview["plan"]["plan_id"]}
        assert request(route, body)[0] == 409
        assert not json.loads(runtime.registry_path.read_text())["goals"]
        code, preview = request(route, {"binding_id": binding["binding_id"], "execute": False})
        assert code == 200
        code, applied = request(route, {**body, "plan_id": preview["plan"]["plan_id"]})
        assert code == 200 and applied["applied"]
        code, readback = request(base)
        assert code == 200
        row = next(row for row in readback["connections"] if row["binding_id"] == binding["binding_id"])
        managed_steward = row["managed_steward"]
        assert {k: v for k, v in managed_steward.items() if k != "presets"} == {
            "available": True, "prepared": True, "scheduling_enabled": False,
            "goal_active": True, "monitor": None,
            "report": {"available": True, "configured": False, "enabled": False},
            "goal_id": applied["actor"]["goal_id"], "agent_id": "steward", "session_id": sid,
        }
        assert [p["preset_id"] for p in managed_steward["presets"]] == [
            "steward-portfolio-watch",
            "steward-delegation-followthrough",
            "steward-stalled-pr-followthrough",
        ]
        assert [p["default_enabled"] for p in managed_steward["presets"]] == [True, False, True]
        assert all(p["enabled"] is False for p in managed_steward["presets"])
        assert store.messages(sid) == before_history and capture.read_bytes() == before_calls
        assert request(route, {**body, "plan_id": preview["plan"]["plan_id"]})[1]["idempotent"]
        monitor_route = route + "/monitor"
        setting = {"binding_id": binding["binding_id"], "operation": "enable", "cadence_minutes": 30}
        assert request(monitor_route, setting, "https://foreign.example")[0] == 403
        assert request(monitor_route, {**setting, "goal_id": "borrowed-goal"})[0] == 409
        assert request(monitor_route, {**setting, "cadence_minutes": True})[0] == 409
        assert request(monitor_route, {**setting, "operation": []})[0] == 409
        code, plan = request(monitor_route, setting)
        assert code == 200 and not plan["applied"]
        assert request(monitor_route, {**setting, "execute": True, "plan_id": "stale"})[0] == 409
        code, enabled = request(monitor_route, {**setting, "execute": True, "plan_id": plan["plan"]["plan_id"]})
        assert code == 200 and enabled["applied"] and enabled["model_invoked"] is False
        row = next(row for row in request(base)[1]["connections"] if row["binding_id"] == binding["binding_id"])
        assert row["managed_steward"]["scheduling_enabled"] is True
        assert row["managed_steward"]["monitor"]["todo_id"] == enabled["monitor"]["todo_id"]
        setting["operation"] = "pause"
        plan = request(monitor_route, setting)[1]["plan"]
        assert request(monitor_route, {**setting, "execute": True, "plan_id": plan["plan_id"]})[0] == 200
        row = next(row for row in request(base)[1]["connections"] if row["binding_id"] == binding["binding_id"])
        assert row["managed_steward"]["scheduling_enabled"] is False
        assert row["managed_steward"]["monitor"]["status"] == "blocked"
        assert store.messages(sid) == before_history and capture.read_bytes() == before_calls
        # Retained configuration remains inspectable after an executor change.
        # Reading it never supplies the original Codex execution authority.
        from datetime import datetime, timezone
        from loopx.capabilities.native_chat.steward_reports import StewardReports
        from loopx.capabilities.periodic_report.cadence_journal import admit_cadence_window, cadence_journal_path

        report_route = route + "/report"
        report_setting = {"binding_id": binding["binding_id"], "operation": "enable",
            "schedule": {"schema_version": "periodic_report_schedule_v0", "schedule_id": "retained-report",
                "timezone": "UTC", "rrule": "FREQ=DAILY;BYHOUR=9;BYMINUTE=0", "start_date": "2001-01-01"}}
        code, report_preview = request(report_route, report_setting)
        assert code == 200
        assert request(report_route, {**report_setting, "execute": True,
            "plan_id": report_preview["plan"]["plan_id"]})[0] == 200
        reports = StewardReports(runtime)
        subscription = reports.subscription(binding["binding_id"])
        actor = applied["actor"]
        admitted = admit_cadence_window(runtime_root=runtime.coordination_runtime_root,
            goal_id=actor["goal_id"], agent_id=actor["agent_id"], subscription=subscription,
            now=datetime.now(timezone.utc), subscription_resolver=lambda: subscription)
        assert admitted["status"] == "pending"
        journal_path = cadence_journal_path(runtime.coordination_runtime_root, actor["goal_id"])
        journal = journal_path.read_bytes()
        expected = next(row for row in request(base)[1]["connections"]
            if row["binding_id"] == binding["binding_id"])["managed_steward"]
        current = transport.bindings.read()
        selected = next(row for row in current["bindings"] if row["binding_id"] == binding["binding_id"])
        selected["executor_endpoint_id"] = "antigravity"
        transport.bindings.path.write_text(json.dumps(current))
        # Core may already have retained this same Session on its qualified
        # Codex fallback. Neither the UI nor native consent chooses a new host.
        allocation = retain_codex_fallback(store, runtime, sid)
        fallback = next(row for row in request(base)[1]["connections"]
            if row["binding_id"] == binding["binding_id"])["managed_steward"]
        assert fallback.pop("execution_available") is True
        assert "execution_error_code" not in fallback and fallback == expected
        assert request(route, {"binding_id": binding["binding_id"]})[0] == 200
        assert request(report_route, report_setting)[0] == 200
        assert request(monitor_route, {**setting, "operation": "enable"})[0] == 200
        assert journal_path.read_bytes() == journal
        assert store.messages(sid) == before_history and capture.read_bytes() == before_calls
        # A historical thread alone cannot qualify an unallocated executor.
        store.update_session(sid, manager_executor_allocation=allocation)
        original_binding, registry = transport.bindings.path.read_bytes(), runtime.registry_path.read_bytes()
        row = next(row for row in request(base)[1]["connections"] if row["binding_id"] == binding["binding_id"])
        state = row["managed_steward"]
        assert state.pop("execution_available") is False
        assert state.pop("execution_error_code") == "unsupported_executor"
        assert state == expected
        assert state["report"]["retained_window_due_at"] == admitted["window"]["due_at"]
        for endpoint, body in [(route, {"binding_id": binding["binding_id"]}),
                (monitor_route, setting), (report_route, report_setting),
                (report_route, {"binding_id": binding["binding_id"], "operation": "pause"}),
                (report_route, {"binding_id": binding["binding_id"], "operation": "cancel"})]:
            assert request(endpoint, body)[0] == 409
        assert journal_path.read_bytes() == journal
        assert transport.bindings.path.read_bytes() == original_binding
        assert runtime.registry_path.read_bytes() == registry
        assert store.messages(sid) == before_history and capture.read_bytes() == before_calls
        selected["executor_endpoint_id"] = "codex"
        transport.bindings.path.write_text(json.dumps(current))
        restored = next(row for row in request(base)[1]["connections"] if row["binding_id"] == binding["binding_id"])
        assert restored["managed_steward"] == expected
        selected["executor_endpoint_id"] = "antigravity"
        selected.pop("managed_actor")
        transport.bindings.path.write_text(json.dumps(current))
        unprepared = next(row for row in request(base)[1]["connections"] if row["binding_id"] == binding["binding_id"])
        assert "managed_steward" not in unprepared
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
