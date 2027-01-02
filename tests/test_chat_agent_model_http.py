from __future__ import annotations

import http.client
import json
from pathlib import Path
import sys
import threading
from types import SimpleNamespace

import pytest

import loopx.chat.server as chat_server
from loopx.chat.store import ChatSessionStore


@pytest.fixture
def current_session_settings(tmp_path, monkeypatch):
    from loopx.chat.runtime import ChatRuntimeController

    store = ChatSessionStore(tmp_path / "runtime")
    home = tmp_path / "codex-home"
    home.mkdir()
    controller = ChatRuntimeController(store=store, codex_bin="codex")
    controller.codex_home = home
    monkeypatch.setattr(chat_server.ChatRequestHandler, "_registry_and_goal", lambda *_: ({}, {}))
    monkeypatch.setattr(chat_server, "_goal_public_context", lambda *_: {
        "project": tmp_path, "objective": "Keep this conversation.", "title": "Fixture"})
    monkeypatch.setattr("loopx.chat.providers.codex_model_options", lambda *_args, **_kwargs: {
        "options": [{"value": "first", "reasoning_efforts": ["low", "high"]},
                    {"value": "second", "reasoning_efforts": ["low", "high"]}]})
    session = store.create_session(goal_id="fixture", agent_id="codex", adapter_kind="codex_app_server",
        upstream_thread_id="original-thread", agent_model_id="first", agent_reasoning_effort="low",
        requested_agent_model_id="first", requested_agent_reasoning_effort="low", upstream_mode="chat")
    from loopx.chat.coordination import PROJECT_CONTEXT_VERSION
    session = store.update_session(session["session_id"], coordination_context_version=PROJECT_CONTEXT_VERSION)
    server = chat_server.ChatHTTPServer(("127.0.0.1", 0), chat_server.ChatRequestHandler)
    server.verbose = False
    server.chat_store, server.runtime_controller = store, controller
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def post(body, action="model-settings"):
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        try:
            connection.request("POST", f"/api/chat/sessions/{session['session_id']}/{action}",
                body=json.dumps(body), headers={"Content-Type": "application/json",
                                              "Origin": f"http://127.0.0.1:{server.server_port}"})
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()
    try:
        yield store, session, post
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
        controller.close()


@pytest.mark.parametrize("busy", [False, True])
def test_current_session_settings_preserve_identity_active_work_and_actual_readback(current_session_settings, busy):
    store, session, post = current_session_settings
    sid = session["session_id"]
    if busy:
        store.update_session(sid, status="busy", active_turn_id="existing-turn")
    before = store.load_session(sid)
    status, body = post({"agent_model_id": "second", "agent_reasoning_effort": "high"})
    assert status == 200, body
    after = store.load_session(sid)
    assert after["session_id"] == sid and after["upstream_thread_id"] == "original-thread"
    assert after["active_turn_id"] == before["active_turn_id"]
    assert after["agent_model_id"] == "first" and after["agent_reasoning_effort"] == "low"
    assert body["session"]["requested_agent_model_id"] == "second"
    assert body["session"]["requested_agent_reasoning_effort"] == "high"
    assert not store.messages(sid) and not list((store.sessions_root / sid / "turns").iterdir())
    reopened = ChatSessionStore(store.root.parent).load_session(sid)
    assert reopened == after


@pytest.mark.parametrize("changes", [
    {"agent_id": "claude-code"}, {"session_mode": "attached_host"},
    {"managed_agent_id": "registered-worker", "goal_id": None},
    {"managed_agent_id": "registered-worker", "executor_endpoint_id": "agy-cli"},
    {"managed_agent_id": "registered-worker", "project_context": {"audience": "bound_group"}},
    {"channel_id": "manager"},
    {"steward_context": {}}, {"upstream_mode": "chat_native_goal"},
    {"upstream_mode": "default"}, {"coordination_context_version": 0},
    {"project_context": {"audience": "bound_owner"}},
])
def test_host_owned_and_legacy_sessions_do_not_offer_or_admit_model_changes(current_session_settings, monkeypatch, changes):
    store, session, post = current_session_settings
    # Feed existing persisted identity to the reader; never test by rewriting a
    # live authority or granting a fabricated external audience.
    original = store.load_session(session["session_id"])
    before = {**original, **changes}
    monkeypatch.setattr(store, "load_session", lambda _sid: dict(before))
    monkeypatch.setattr(chat_server.ChatRequestHandler, "_session_context", lambda *_: {})
    assert store.public_session(before)["model_settings_supported"] is False
    status, body = post({"agent_model_id": "second", "agent_reasoning_effort": "high"})
    assert status == 424 and body["error_code"] == "unsupported_configuration"
    assert ChatSessionStore(store.root.parent).load_session(session["session_id"]) == original


def test_current_session_setting_changes_are_isolated(current_session_settings):
    store, session, post = current_session_settings
    other = store.create_session(goal_id="fixture", agent_id="codex", adapter_kind="codex_app_server",
        upstream_thread_id="another-thread", agent_model_id="first", upstream_mode="chat")
    assert post({"agent_model_id": "second", "agent_reasoning_effort": "high"})[0] == 200
    assert store.load_session(other["session_id"]) == other


@pytest.mark.parametrize("message,expected_status", [("Original message.", 202), ("Conflicting message.", 400)])
def test_completed_request_retry_keeps_its_receipt_after_later_settings_change(current_session_settings, monkeypatch, message, expected_status):
    from loopx.chat.runtime import ChatRuntimeController
    store, session, post = current_session_settings
    sid = session["session_id"]
    accepted = store.accept_managed_turn(sid, client_turn_id="original-send", message="Original message.")
    store.update_turn(sid, accepted.turn["turn_id"], status="completed", response={"message": "Original answer."})
    store.update_session(sid, status="ready", active_turn_id=None)
    assert post({"agent_model_id": "second", "agent_reasoning_effort": "high"})[0] == 200
    before = store.load_session(sid)
    monkeypatch.setattr(ChatRuntimeController, "_ensure_adapter_locked", lambda *_a, **_kw: pytest.fail(
        "Recovering an existing receipt cannot prepare or dispatch a later configuration"))
    status, body = post({"client_turn_id": "original-send", "message": message}, "turns")
    assert status == expected_status
    if status == 202:
        assert body["created"] is False and body["turn_id"] == accepted.turn["turn_id"]
    assert store.load_session(sid) == before


@pytest.mark.parametrize("failure", [ValueError("grant revoked"), OSError("provider unavailable"), KeyError("closed")])
def test_configuration_preparation_failure_is_known_non_delivery(current_session_settings, monkeypatch, failure):
    from loopx.chat.runtime import ChatRuntimeController
    store, session, post = current_session_settings
    assert post({"agent_model_id": "second", "agent_reasoning_effort": "high"})[0] == 200
    monkeypatch.setattr(ChatRuntimeController, "_ensure_adapter_locked", lambda *_a, **_kw: (_ for _ in ()).throw(failure))
    monkeypatch.setattr(store, "accept_managed_turn", lambda *_a, **_kw: pytest.fail("Failed preparation must precede admission"))
    status, body = post({"client_turn_id": "explicit-send", "message": "Keep this draft."}, "turns")
    assert status == 424 and body["delivery_state"] == "not_delivered" and body["turn_replay_safe"] is True
    assert not store.messages(session["session_id"])
    assert not list((store.sessions_root / session["session_id"] / "turns").iterdir())


@pytest.mark.parametrize("client_id", ["invalid/id", "invalid id", "invalid:identity"])
def test_invalid_turn_identity_is_rejected_before_pending_model_preparation(current_session_settings, monkeypatch, client_id):
    from loopx.chat.agent import CodexChatAgentError
    from loopx.chat.runtime import ChatRuntimeController
    store, session, post = current_session_settings
    assert post({"agent_model_id": "second", "agent_reasoning_effort": "high"})[0] == 200
    before = store.load_session(session["session_id"])
    preparations = []
    def prepare(*_args, **_kwargs):
        preparations.append(True)
        raise CodexChatAgentError("Native configuration rejected", error_code="unsupported_configuration", gate=None)
    monkeypatch.setattr(ChatRuntimeController, "_ensure_adapter_locked", prepare)
    status, body = post({"client_turn_id": client_id, "message": "Invalid identity must start no native operation."}, "turns")
    assert status == 400 and "compact opaque id" in body["error"]
    assert not preparations
    assert store.load_session(session["session_id"]) == before
    assert not store.messages(session["session_id"])


@pytest.mark.parametrize("body", [{"agent_model_id": "unknown"},
    {"agent_model_id": "second", "agent_reasoning_effort": "unsupported"},
    {"agent_model_id": "second", "origin": "lark"}, {"agent_reasoning_effort": "high"}])
def test_current_session_settings_refuse_invalid_or_claimed_authority_without_changes(current_session_settings, body):
    store, session, post = current_session_settings
    before = store.load_session(session["session_id"])
    status, _ = post(body)
    assert status in {400, 424}
    assert store.load_session(session["session_id"]) == before


def test_current_session_settings_do_not_modify_a_session_closed_during_catalog_read(current_session_settings, monkeypatch):
    store, session, post = current_session_settings
    def catalog(*_args, **_kwargs):
        store.update_session(session["session_id"], status="closed")
        return {"options": [{"value": "second", "reasoning_efforts": ["low", "high"]}]}
    monkeypatch.setattr("loopx.chat.providers.codex_model_options", catalog)
    status, _ = post({"agent_model_id": "second", "agent_reasoning_effort": "high"})
    assert status == 404
    saved = store.load_session(session["session_id"])
    assert saved["status"] == "closed" and saved["requested_agent_model_id"] == "first"


@pytest.mark.parametrize("failure", ["unavailable", "write"])
def test_current_session_settings_failure_preserves_previous_values(current_session_settings, monkeypatch, failure):
    store, session, post = current_session_settings
    before = store.load_session(session["session_id"])
    if failure == "unavailable":
        monkeypatch.setattr("loopx.chat.providers.codex_model_options", lambda *_a, **_kw: None)
    else:
        monkeypatch.setattr(store, "update_session", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("write refused")))
    status, _ = post({"agent_model_id": "second", "agent_reasoning_effort": "high"})
    assert status == (424 if failure == "unavailable" else 503)
    assert store.load_session(session["session_id"]) == before


@pytest.mark.parametrize("value", ["vendor/model  fast", "vendor/model-fast", " vendor/model "])
def test_http_session_preserves_exact_model_value(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    status, payload, received = _create_session(tmp_path, monkeypatch, value)
    assert status == 201, payload
    assert received == [value]
    assert payload["session"]["agent_model_id"] == value


@pytest.mark.parametrize("value", ["model\nnext", "model\tfast", "x" * 161, "   "])
def test_http_session_rejects_invalid_model_before_start(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    status, payload, received = _create_session(tmp_path, monkeypatch, value)
    assert status == 400, payload
    assert received == []
    assert "agent_model_id" in payload["error"]


def _create_session(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str) -> tuple[int, dict, list[str]]:
    received: list[str] = []
    store = ChatSessionStore(tmp_path / "runtime")
    monkeypatch.setattr(chat_server.ChatRequestHandler, "_registry_and_goal", lambda _self, _goal: ({}, {}))
    monkeypatch.setattr(chat_server, "_goal_public_context", lambda *_args: {
        "project": tmp_path, "objective": "Validate model input.", "title": "Fixture",
    })

    def open_session(**kwargs):
        model = kwargs["agent_model_id"]
        received.append(model)
        return store.create_session(
            goal_id="fixture", agent_id="fixture-acp", adapter_kind="acp",
            upstream_thread_id="fixture-thread", agent_model_id=model,
        ), False

    monkeypatch.setattr(chat_server, "open_chat_session", open_session)
    server = chat_server.ChatHTTPServer(("127.0.0.1", 0), chat_server.ChatRequestHandler)
    server.verbose = False
    server.selected_goal_id = "fixture"
    server.chat_store = store
    server.runtime_controller = SimpleNamespace(close=lambda: None)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    connection = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
    try:
        connection.request("POST", "/api/chat/sessions", body=json.dumps({
            "goal_id": "fixture", "agent_id": "fixture-acp", "agent_model_id": value, "mode": "new",
        }), headers={"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{server.server_port}"})
        response = connection.getresponse()
        return response.status, json.loads(response.read()), received
    finally:
        connection.close()
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


@pytest.mark.parametrize("requested", [None, "explicit-model"])
def test_native_resolved_model_survives_restart_without_turning_default_into_pin(tmp_path, monkeypatch, requested):
    from loopx.chat.runtime import ChatRuntimeController, CodexAppServerAdapter

    store = ChatSessionStore(tmp_path / "runtime")
    runtime = ChatRuntimeController(store=store, codex_bin="codex")
    monkeypatch.setattr(runtime, "capabilities", lambda: [
        {"agent_id": "codex", "available": True, "adapter_kind": "codex_app_server"},
    ])
    calls = []

    def start(**kwargs):
        calls.append(kwargs)
        resolved = requested or ("runtime-default" if len(calls) == 1 else "new-runtime-default")
        return CodexAppServerAdapter(SimpleNamespace(
            model=resolved, resolved_model=resolved, thread_id="native-thread", process=SimpleNamespace(poll=lambda: None), close=lambda: None,
        ))

    monkeypatch.setattr(runtime, "_start_adapter", start)
    try:
        session, _ = runtime.open_session(goal_id="fixture", agent_id="codex", work_dir=tmp_path,
            objective="Check the model.", mode="new", agent_model_id=requested)
        assert store.public_session(session)["agent_model_id"] == (requested or "runtime-default")
        assert session["requested_agent_model_id"] == requested
        runtime.adapters.clear()  # Only this disposable controller restarts; no native Turn runs.
        restored, reused = runtime.open_session(goal_id="fixture", agent_id="codex", work_dir=tmp_path,
            objective="Check the model.", mode="resume_latest")
        assert reused and restored["session_id"] == session["session_id"]
        assert calls[-1]["resume_thread_id"] == "native-thread"
        assert calls[-1]["agent_config"] == ({"model": requested} if requested else None)
        assert store.public_session(restored)["agent_model_id"] == (requested or "new-runtime-default")
        assert not store.messages(session["session_id"])
        assert not list((store.sessions_root / session["session_id"] / "turns").iterdir())
    finally:
        runtime.close()


def test_http_replay_withholds_legacy_raw_reasoning_without_rewriting_history(tmp_path):
    store = ChatSessionStore(tmp_path / "runtime")
    session = store.create_session(goal_id="fixture", agent_id="codex", adapter_kind="codex_app_server",
        upstream_thread_id="native-thread")
    sid = session["session_id"]
    turn, _ = store.create_turn(sid, client_turn_id="original", message="Inspect.")
    tid = turn["turn_id"]
    store.append_event(sid, tid, kind="agent.phase", payload={"label": "Agent working", "step": {
        "id": "legacy", "kind": "reasoning", "state": "completed", "title": "raw-private-fixture",
        "detail": "raw-private-fixture", "duration_ms": 12,
    }})
    store.append_event(sid, tid, kind="agent.phase", payload={"label": "Agent working", "step": {
        "id": "summary", "kind": "reasoning", "state": "completed", "title": "Public summary",
        "detail": "Public summary", "reasoning_summary": True,
    }})
    store.update_turn(sid, tid, status="completed")
    store.append_event(sid, tid, kind="turn.completed", payload={"message": "Done."})
    server = chat_server.ChatHTTPServer(("127.0.0.1", 0), chat_server.ChatRequestHandler)
    server.verbose = False
    server.chat_store = store
    # A completed replay has no exited execution to recover. Keep the HTTP
    # fixture's terminal recovery hook aligned with the real controller.
    server.runtime_controller = SimpleNamespace(
        close=lambda: None, recover_exited_turn=lambda *_: None, owns_turn_worker=lambda *_: False,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
    try:
        connection.request("GET", f"/api/chat/sessions/{sid}/turns/{tid}/events")
        response = connection.getresponse()
        body = response.read().decode()
        assert response.status == 200
        assert "raw-private-fixture" not in body
        assert "Public summary" in body and '"duration_ms":12' in body
        assert "raw-private-fixture" in json.dumps(store.events_after(sid, tid, "0")), "Readback must not rewrite stored history"
    finally:
        connection.close()
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def _managed_session_server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, agent_id: str,
                            adapter_kind: str, upstream_mode: str, model: str, effort: str | None = None):
    from loopx.chat.coordination import PROJECT_CONTEXT_VERSION
    from loopx.chat.runtime import ChatRuntimeController

    store = ChatSessionStore(tmp_path / "runtime")
    home = tmp_path / "codex-home"
    home.mkdir(exist_ok=True)
    controller = ChatRuntimeController(store=store, codex_bin="codex")
    controller.codex_home = home
    monkeypatch.setattr(chat_server.ChatRequestHandler, "_registry_and_goal", lambda *_: ({}, {}))
    monkeypatch.setattr(chat_server, "_goal_public_context", lambda *_: {
        "project": tmp_path, "objective": "Keep this managed conversation.", "title": "Fixture"})
    session = store.create_session(
        goal_id="fixture", agent_id=agent_id, executor_endpoint_id=agent_id,
        adapter_kind=adapter_kind, upstream_thread_id=f"{agent_id}-thread",
        agent_model_id=model, agent_reasoning_effort=effort,
        requested_agent_model_id=model, requested_agent_reasoning_effort=effort,
        upstream_mode=upstream_mode, managed_agent_id="worker",
        managed_workspace_path=str(tmp_path.resolve()), channel_id="agent.worker",
    )
    session = store.update_session(session["session_id"], coordination_context_version=PROJECT_CONTEXT_VERSION)
    server = chat_server.ChatHTTPServer(("127.0.0.1", 0), chat_server.ChatRequestHandler)
    server.verbose = False
    server.chat_store, server.runtime_controller = store, controller
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def post(path: str, body: dict):
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=5)
        try:
            connection.request("POST", path, body=json.dumps(body),
                headers={"Content-Type": "application/json", "Origin": f"http://127.0.0.1:{server.server_port}"})
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    def cleanup():
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
        controller.close()

    return store, controller, session, post, cleanup


@pytest.mark.parametrize("agent_id,runtime_id", [
    ("agy-cli", "antigravity"), ("opencode", "opencode"), ("pi", "pi"),
])
def test_managed_oar_same_executor_model_settings_and_negative_cases(tmp_path, monkeypatch, agent_id, runtime_id):
    from loopx.capabilities.native_chat.model_settings import session_model_settings_pending

    store, controller, session, post, cleanup = _managed_session_server(
        tmp_path, monkeypatch, agent_id=agent_id, adapter_kind="oar_runtime",
        upstream_mode="default", model="first-model", effort="medium",
    )
    sid = session["session_id"]
    monkeypatch.setattr(controller, "capabilities", lambda: [{
        "agent_id": agent_id, "display_name": agent_id, "adapter_kind": "oar_runtime",
        "oar_runtime_id": runtime_id, "source": "builtin_oar", "available": False,
        "unavailable_reason": "oar_read_only_unavailable", "managed_unrestricted_available": True,
    }])
    monkeypatch.setattr("loopx.chat.oar_chat_adapter.default_oar_client", lambda: SimpleNamespace(
        probe_runtime=lambda rid, **_kw: {
            "available": True,
            "models": {"kind": "ok", "models": [
                {"id": "first-model", "displayName": "First", "effortLevels": ["low", "medium", "high"]},
                {"id": "second-model", "displayName": "Second", "effortLevels": ["low", "high"]},
            ]},
        } if rid == runtime_id else {"available": False},
    ))
    try:
        assert store.public_session(session)["model_settings_supported"] is True

        opt_status, opt_body = post("/api/chat/agent-model-options", {"goal_id": "fixture", "agent_id": agent_id})
        assert opt_status == 200 and opt_body["supported"] is True
        assert [row["value"] for row in opt_body["model"]["options"]] == ["first-model", "second-model"]
        sess_opt_status, sess_opt_body = post("/api/chat/agent-model-options", {
            "goal_id": "fixture", "agent_id": agent_id, "session_id": sid,
        })
        assert sess_opt_status == 200 and sess_opt_body["supported"] is True
        assert [row["value"] for row in sess_opt_body["model"]["options"]] == ["first-model", "second-model"]

        # Reject missing or malformed snapshot guards on managed sessions.
        before = store.load_session(sid)
        for missing_body in (
            {"agent_model_id": "second-model", "agent_reasoning_effort": "high"},
            {"agent_model_id": "second-model", "expected_agent_id": agent_id},
            {"agent_model_id": "second-model", "if_session_updated_at": before["updated_at"]},
            {"agent_model_id": "second-model", "expected_agent_id": "", "if_session_updated_at": before["updated_at"]},
            {"agent_model_id": "second-model", "expected_agent_id": agent_id, "if_session_updated_at": "   "},
        ):
            missing_status, _ = post(f"/api/chat/sessions/{sid}/model-settings", missing_body)
            assert missing_status == 400, missing_body
        assert store.load_session(sid) == before

        # Reject invalid model & effort without mutating the session.
        bad_model_status, bad_model = post(f"/api/chat/sessions/{sid}/model-settings", {
            "agent_model_id": "gpt-6-luna", "agent_reasoning_effort": "high",
            "expected_agent_id": agent_id, "if_session_updated_at": before["updated_at"],
        })
        assert bad_model_status == 424 and bad_model["error_code"] == "unsupported_configuration"
        bad_effort_status, bad_effort = post(f"/api/chat/sessions/{sid}/model-settings", {
            "agent_model_id": "second-model", "agent_reasoning_effort": "ultra",
            "expected_agent_id": agent_id, "if_session_updated_at": before["updated_at"],
        })
        assert bad_effort_status == 424 and bad_effort["error_code"] == "unsupported_configuration"
        assert store.load_session(sid) == before

        # Even a snapshot from before the running turn remains valid for this dial.
        revision = store.public_session(before)["model_settings_revision"]
        store.update_session(sid, status="busy", active_turn_id="active-turn")
        status, body = post(f"/api/chat/sessions/{sid}/model-settings", {
            "agent_model_id": "second-model", "agent_reasoning_effort": "high",
            "expected_agent_id": agent_id, "if_model_settings_revision": revision,
        })
        assert status == 200, body
        after = store.load_session(sid)
        assert after["status"] == "busy" and after["active_turn_id"] == "active-turn"
        assert after["session_id"] == sid
        assert after["upstream_thread_id"] == f"{agent_id}-thread"
        assert after["agent_id"] == agent_id and after["executor_endpoint_id"] == agent_id
        assert after["agent_model_id"] == "first-model"
        assert body["session"]["requested_agent_model_id"] == "second-model"
        assert body["session"]["requested_agent_reasoning_effort"] == "high"
        assert body["session"]["managed_permission"]["required_mode"] == "unrestricted_explicit"
        assert session_model_settings_pending(after) is True
    finally:
        cleanup()


@pytest.mark.parametrize("race", ["progress", "selection", "binding"])
def test_running_model_settings_compare_intent_under_store_lock(tmp_path, monkeypatch, race):
    from loopx.capabilities.native_chat.model_settings import session_model_settings_pending

    store, _, session, post, cleanup = _managed_session_server(
        tmp_path, monkeypatch, agent_id="codex", adapter_kind="codex_app_server",
        upstream_mode="chat", model="first", effort="low",
    )
    sid = session["session_id"]
    revision = store.public_session(session)["model_settings_revision"]
    edit = {"agent_model_id": "second", "agent_reasoning_effort": "high",
            "expected_agent_id": "codex", "if_model_settings_revision": revision}
    url = f"/api/chat/sessions/{sid}/model-settings"

    def catalog(*args, **kwargs):
        # Interleave a write *after* validation of the incoming session.
        store.update_session(sid, **{
            "progress": {"last_activity_at": "2026-03-01T00:01:00Z", "agent_reasoning_effort": "medium"},
            "selection": {"requested_agent_reasoning_effort": "medium"},
            "binding": {"upstream_thread_id": "different-thread"},
        }[race])
        return {"options": [{"value": "second", "reasoning_efforts": ["low", "high"]}]}

    monkeypatch.setattr("loopx.chat.providers.codex_model_options", catalog)
    try:
        store.update_session(sid, status="resuming", active_turn_id="in-flight")
        status, body = post(url, edit)
        if race != "progress":
            assert status == 409 and body["error_code"] == "session_conflict"
            assert store.load_session(sid).get("requested_agent_model_id") != "second"
            return
        assert status == 200, body
        saved = body["session"]
        assert saved["active_turn_id"] == "in-flight" and saved["agent_reasoning_effort"] == "medium"
        assert saved["model_settings_revision"] != revision
        assert post(url, edit)[0] == 409
        edit.update(if_model_settings_revision=saved["model_settings_revision"], agent_reasoning_effort="low")
        assert post(url, edit)[0] == 200
        # Late observations from the original turn must not consume the pending edit.
        done = store.update_session(sid, status="ready", active_turn_id=None, agent_model_id="first")
        assert done["requested_agent_reasoning_effort"] == "low" and session_model_settings_pending(done)
        observed = store.update_session(sid, agent_model_id="second", agent_reasoning_effort="low")
        assert not session_model_settings_pending(observed)
    finally:
        cleanup()


def test_managed_codex_and_claude_same_executor_model_settings(tmp_path, monkeypatch):
    # Managed Codex
    store, _controller, session, post, cleanup = _managed_session_server(
        tmp_path / "codex", monkeypatch, agent_id="codex", adapter_kind="codex_app_server",
        upstream_mode="chat", model="first", effort="low",
    )
    monkeypatch.setattr("loopx.chat.providers.codex_model_options", lambda *_a, **_kw: {
        "options": [{"value": "first", "reasoning_efforts": ["low", "high"]},
                    {"value": "second", "reasoning_efforts": ["low", "high"]}]})
    try:
        sid = session["session_id"]
        assert store.public_session(session)["model_settings_supported"] is True
        status, body = post(f"/api/chat/sessions/{sid}/model-settings", {
            "agent_model_id": "second", "agent_reasoning_effort": "high",
            "expected_agent_id": "codex", "if_session_updated_at": session["updated_at"],
        })
        assert status == 200 and body["session"]["requested_agent_model_id"] == "second"
        assert body["session"]["requested_agent_reasoning_effort"] == "high"
        assert store.load_session(sid)["upstream_thread_id"] == "codex-thread"
    finally:
        cleanup()

    # Managed Claude Code OAR must use the real OAR catalog even when capabilities()
    # still reports the built-in claude_code_cli row.
    claude_root = tmp_path / "claude"
    claude_root.mkdir(exist_ok=True)
    observed_calls: list[tuple[str, str | None]] = []
    store, controller, session, post, cleanup = _managed_session_server(
        claude_root, monkeypatch, agent_id="claude-code", adapter_kind="oar_runtime",
        upstream_mode="default", model="claude-sonnet-4-6", effort="high",
    )
    monkeypatch.setattr(controller, "capabilities", lambda: [{
        "agent_id": "claude-code", "display_name": "Claude Code", "adapter_kind": "claude_code_cli",
        "oar_runtime_id": "claude", "source": "builtin", "available": True,
        "managed_unrestricted_available": True,
    }])
    monkeypatch.setattr("loopx.chat.oar_chat_adapter.default_oar_client", lambda: SimpleNamespace(
        probe_runtime=lambda rid, **kw: (
            observed_calls.append((rid, kw.get("cwd"))) or {
                "available": True,
                "models": {"kind": "ok", "models": [
                    {"id": "claude-sonnet-4-6", "displayName": "Claude Sonnet 4.6",
                     "effortLevels": ["low", "medium", "high"], "default": True},
                    {"id": "claude-opus-4-6", "displayName": "Claude Opus 4.6", "effortLevels": []},
                    {"id": "fable", "displayName": "Fable", "disabled": True, "effortLevels": ["low"]},
                ]},
            } if rid == "claude" else {"available": False}
        ),
    ))
    try:
        sid = session["session_id"]
        assert store.public_session(session)["model_settings_supported"] is True

        opt_status, opt_body = post("/api/chat/agent-model-options", {
            "goal_id": "fixture", "agent_id": "claude-code", "session_id": sid,
        })
        assert opt_status == 200 and opt_body["supported"] is True
        assert [row["value"] for row in opt_body["model"]["options"]] == [
            "claude-sonnet-4-6", "claude-opus-4-6",
        ]
        assert observed_calls[-1] == ("claude", str(claude_root.resolve()))

        # Disabled/unavailable models (e.g. fable) and unsupported effort are rejected honestly.
        before = store.load_session(sid)
        for payload in (
            {"agent_model_id": "fable"},
            {"agent_model_id": "gpt-6-luna"},
            {"agent_model_id": "claude-opus-4-6", "agent_reasoning_effort": "high"},
        ):
            bad_status, bad_body = post(f"/api/chat/sessions/{sid}/model-settings", {
                **payload,
                "expected_agent_id": "claude-code",
                "if_session_updated_at": before["updated_at"],
            })
            assert bad_status == 424 and bad_body["error_code"] == "unsupported_configuration"
        assert store.load_session(sid) == before

        # Concrete Claude model ID with catalog effort works.
        ok_status, ok_body = post(f"/api/chat/sessions/{sid}/model-settings", {
            "agent_model_id": "claude-sonnet-4-6", "agent_reasoning_effort": "medium",
            "expected_agent_id": "claude-code", "if_session_updated_at": before["updated_at"],
        })
        assert ok_status == 200, ok_body
        assert ok_body["session"]["requested_agent_model_id"] == "claude-sonnet-4-6"
        assert ok_body["session"]["requested_agent_reasoning_effort"] == "medium"

        # Switching to a model without effort support omits requested effort without corrupting observed effort.
        opus_status, opus_body = post(f"/api/chat/sessions/{sid}/model-settings", {
            "agent_model_id": "claude-opus-4-6",
            "expected_agent_id": "claude-code", "if_session_updated_at": ok_body["session"]["updated_at"],
        })
        assert opus_status == 200, opus_body
        assert opus_body["session"]["requested_agent_model_id"] == "claude-opus-4-6"
        assert opus_body["session"]["requested_agent_reasoning_effort"] is None
        assert opus_body["session"]["agent_reasoning_effort"] == "high"
        assert store.load_session(sid)["upstream_thread_id"] == "claude-code-thread"
    finally:
        cleanup()


def test_agent_model_options_claude_oar_capability_uses_real_catalog(tmp_path, monkeypatch):
    store, controller, _session, post, cleanup = _managed_session_server(
        tmp_path / "claude-oar", monkeypatch, agent_id="claude-code", adapter_kind="oar_runtime",
        upstream_mode="default", model="claude-sonnet-4-6", effort="low",
    )
    monkeypatch.setattr(controller, "capabilities", lambda: [{
        "agent_id": "claude-code", "display_name": "Claude Code", "adapter_kind": "oar_runtime",
        "oar_runtime_id": "claude", "source": "builtin_oar", "available": False,
        "unavailable_reason": "oar_read_only_unavailable", "managed_unrestricted_available": True,
    }])
    monkeypatch.setattr("loopx.chat.oar_chat_adapter.default_oar_client", lambda: SimpleNamespace(
        probe_runtime=lambda rid, **_kw: {
            "available": True,
            "models": {"kind": "ok", "models": [
                {"id": "claude-sonnet-4-6", "displayName": "Claude Sonnet 4.6", "effortLevels": ["low", "high"]},
                {"id": "fable", "displayName": "Fable", "disabled": True},
            ]},
        } if rid == "claude" else {"available": False},
    ))
    try:
        status, body = post("/api/chat/agent-model-options", {"goal_id": "fixture", "agent_id": "claude-code"})
        assert status == 200 and body["supported"] is True
        assert [row["value"] for row in body["model"]["options"]] == ["claude-sonnet-4-6"]
        assert store is not None
    finally:
        cleanup()


def test_agent_model_options_session_scoped_discovery_and_guards(tmp_path, monkeypatch):
    # 1) Codex session-scoped discovery uses checked_session_home (1:1 with save validation).
    codex_root = tmp_path / "codex-scoped"
    codex_root.mkdir()
    session_home = tmp_path / "session-codex-home"
    session_home.mkdir()
    seen_homes: list[Path | None] = []
    store, _controller, session, post, cleanup = _managed_session_server(
        codex_root, monkeypatch, agent_id="codex", adapter_kind="codex_app_server",
        upstream_mode="chat", model="first", effort="low",
    )
    _controller.codex_bin = sys.executable
    monkeypatch.setattr(
        "loopx.capabilities.native_chat.codex_context.checked_session_home",
        lambda _default, _session: session_home,
    )
    monkeypatch.setattr(
        "loopx.chat.providers.codex_model_options",
        lambda _bin, codex_home=None: (
            seen_homes.append(codex_home) or {
                "options": [{"value": "scoped-model" if codex_home == session_home else "default-model",
                             "reasoning_efforts": ["low", "high"]}],
            }
        ),
    )
    try:
        sid = session["session_id"]
        # With session_id -> session-specific Codex home.
        status, body = post("/api/chat/agent-model-options", {
            "goal_id": "fixture", "agent_id": "codex", "session_id": sid,
        })
        assert status == 200 and body["supported"] is True
        assert [row["value"] for row in body["model"]["options"]] == ["scoped-model"]
        assert seen_homes[-1] == session_home

        # Without session_id -> backward-compatible default discovery.
        compat_status, compat_body = post("/api/chat/agent-model-options", {
            "goal_id": "fixture", "agent_id": "codex",
        })
        assert compat_status == 200 and compat_body["supported"] is True
        assert [row["value"] for row in compat_body["model"]["options"]] == ["default-model"]

        # Negative guards on session_id.
        for payload, expected in (
            ({"goal_id": "fixture", "agent_id": "codex", "session_id": "missing-session"}, 404),
            ({"goal_id": "fixture", "agent_id": "agy-cli", "session_id": sid}, 400),
            ({"goal_id": "other-goal", "agent_id": "codex", "session_id": sid}, 400),
            ({"goal_id": "fixture", "agent_id": "codex", "session_id": sid, "project_ref": "proj-1"}, 400),
            ({"goal_id": "fixture", "agent_id": "codex", "session_id": ""}, 400),
            ({"goal_id": "fixture", "agent_id": "codex", "session_id": 123}, 400),
        ):
            err_status, _ = post("/api/chat/agent-model-options", payload)
            assert err_status == expected, (payload, err_status)

        # Unsupported/host-owned session refuses session-scoped discovery.
        original = store.load_session(sid)
        monkeypatch.setattr(store, "load_session", lambda _sid: {**original, "project_context": {"audience": "bound_owner"}})
        monkeypatch.setattr(chat_server.ChatRequestHandler, "_session_context", lambda *_: {})
        denied_status, denied_body = post("/api/chat/agent-model-options", {
            "goal_id": "fixture", "agent_id": "codex", "session_id": sid,
        })
        assert denied_status == 424 and denied_body["error_code"] == "unsupported_configuration"
    finally:
        cleanup()

    # 2) OAR session-scoped discovery passes verified observed_worktree rather than workspace fallback.
    oar_root = tmp_path / "oar-scoped"
    oar_root.mkdir()
    verified_wt = tmp_path / "verified-worktree"
    verified_wt.mkdir()
    seen_cwds: list[str | None] = []
    store, controller, session, post, cleanup = _managed_session_server(
        oar_root, monkeypatch, agent_id="agy-cli", adapter_kind="oar_runtime",
        upstream_mode="default", model="gemini-4-neon", effort="medium",
    )
    sid = session["session_id"]
    oar_original = store.load_session(sid)
    monkeypatch.setattr(store, "load_session", lambda _sid: {**oar_original, "managed_worktree": {"path": str(verified_wt)}})
    monkeypatch.setattr(
        "loopx.capabilities.native_chat.managed_worktree.observed_worktree",
        lambda _store, _session: verified_wt,
    )
    monkeypatch.setattr("loopx.chat.oar_chat_adapter.default_oar_client", lambda: SimpleNamespace(
        probe_runtime=lambda rid, **kw: (
            seen_cwds.append(kw.get("cwd")) or {
                "available": True,
                "models": {"kind": "ok", "models": [
                    {"id": "gemini-4-neon", "displayName": "Gemini 4 Neon", "effortLevels": ["low", "medium"]},
                ]},
            } if rid == "antigravity" else {"available": False}
        ),
    ))
    try:
        wt_status, wt_body = post("/api/chat/agent-model-options", {
            "goal_id": "fixture", "agent_id": "agy-cli", "session_id": sid,
        })
        assert wt_status == 200 and wt_body["supported"] is True
        assert seen_cwds == [str(verified_wt)]
    finally:
        cleanup()


def test_managed_model_settings_rejects_stale_executor_after_in_place_handoff(tmp_path, monkeypatch):
    store, _controller, session, post, cleanup = _managed_session_server(
        tmp_path, monkeypatch, agent_id="opencode", adapter_kind="oar_runtime",
        upstream_mode="default", model="shared-model", effort="medium",
    )
    sid = session["session_id"]
    stale_executor = session["agent_id"]
    stale_updated_at = session["updated_at"]
    probed_runtimes: list[str] = []

    monkeypatch.setattr("loopx.chat.oar_chat_adapter.default_oar_client", lambda: SimpleNamespace(
        probe_runtime=lambda rid, **_kw: (
            probed_runtimes.append(rid) or {
                "available": True,
                "models": {"kind": "ok", "models": [
                    {"id": "shared-model", "displayName": "Shared", "effortLevels": ["low", "high"]},
                ]},
            } if rid in {"opencode", "pi"} else {"available": False}
        ),
    ))
    try:
        # In-place handoff reuses the same session_id on a replacement executor with overlapping model ID.
        handed_off = store.handoff_managed_session(
            store.load_session(sid),
            {
                "agent_id": "pi",
                "executor_endpoint_id": "pi",
                "adapter_kind": "oar_runtime",
                "upstream_mode": "default",
                "upstream_thread_id": "pi-thread",
                "agent_model_id": "shared-model",
                "agent_reasoning_effort": "low",
                "agent_service_tier": None,
                "requested_agent_model_id": "shared-model",
                "requested_agent_reasoning_effort": "low",
            },
            before_publish=lambda: None,
        )
        assert handed_off["session_id"] == sid
        assert handed_off["agent_id"] == "pi"
        assert handed_off["updated_at"] != stale_updated_at

        # Stale save from old executor window must return 409 before catalog probe or write.
        stale_status, stale_body = post(f"/api/chat/sessions/{sid}/model-settings", {
            "agent_model_id": "shared-model",
            "agent_reasoning_effort": "high",
            "expected_agent_id": stale_executor,
            "if_session_updated_at": stale_updated_at,
        })
        assert stale_status == 409 and stale_body["error_code"] == "session_conflict"
        assert probed_runtimes == []
        after_stale = store.load_session(sid)
        assert after_stale == handed_off
        assert after_stale["agent_id"] == "pi"
        assert after_stale["requested_agent_reasoning_effort"] == "low"

        # Fresh snapshot save against the replacement executor succeeds.
        fresh_status, fresh_body = post(f"/api/chat/sessions/{sid}/model-settings", {
            "agent_model_id": "shared-model",
            "agent_reasoning_effort": "high",
            "expected_agent_id": "pi",
            "if_session_updated_at": handed_off["updated_at"],
        })
        assert fresh_status == 200, fresh_body
        assert fresh_body["session"]["agent_id"] == "pi"
        assert fresh_body["session"]["requested_agent_reasoning_effort"] == "high"
    finally:
        cleanup()


def test_managed_model_settings_rejects_handoff_racing_between_load_and_atomic_write(tmp_path, monkeypatch):
    store, _controller, session, post, cleanup = _managed_session_server(
        tmp_path, monkeypatch, agent_id="opencode", adapter_kind="oar_runtime",
        upstream_mode="default", model="shared-model", effort="medium",
    )
    sid = session["session_id"]
    stale_updated_at = session["updated_at"]
    raced_session: dict = {}

    def racing_probe(rid, **_kw):
        if rid == "opencode" and not raced_session:
            raced_session.update(store.handoff_managed_session(
                store.load_session(sid),
                {
                    "agent_id": "pi",
                    "executor_endpoint_id": "pi",
                    "adapter_kind": "oar_runtime",
                    "upstream_mode": "default",
                    "upstream_thread_id": "pi-race-thread",
                    "agent_model_id": "shared-model",
                    "agent_reasoning_effort": "low",
                    "agent_service_tier": None,
                    "requested_agent_model_id": "shared-model",
                    "requested_agent_reasoning_effort": "low",
                },
                before_publish=lambda: None,
            ))
        return {
            "available": True,
            "models": {"kind": "ok", "models": [
                {"id": "shared-model", "displayName": "Shared", "effortLevels": ["low", "high"]},
            ]},
        } if rid == "opencode" else {"available": False}

    monkeypatch.setattr("loopx.chat.oar_chat_adapter.default_oar_client", lambda: SimpleNamespace(
        probe_runtime=racing_probe,
    ))
    try:
        status, body = post(f"/api/chat/sessions/{sid}/model-settings", {
            "agent_model_id": "shared-model",
            "agent_reasoning_effort": "high",
            "expected_agent_id": "opencode",
            "if_session_updated_at": stale_updated_at,
        })
        assert status == 409 and body["error_code"] == "session_conflict"
        persisted = store.load_session(sid)
        assert raced_session
        assert persisted == raced_session
        assert persisted["agent_id"] == "pi"
        assert persisted["requested_agent_reasoning_effort"] == "low"
    finally:
        cleanup()


def test_ordinary_codex_model_switch_preserves_424_on_unsupported_inherited_effort(current_session_settings, monkeypatch):
    store, session, post = current_session_settings
    sid = session["session_id"]
    monkeypatch.setattr("loopx.chat.providers.codex_model_options", lambda *_args, **_kwargs: {
        "options": [
            {"value": "first", "reasoning_efforts": ["low", "high"]},
            {"value": "new-model-high-only", "reasoning_efforts": ["high"]},
        ]
    })
    before = store.load_session(sid)
    assert before.get("managed_agent_id") is None
    assert before["requested_agent_reasoning_effort"] == "low"

    status, body = post({"agent_model_id": "new-model-high-only"})
    assert status == 424, body
    assert body["error_code"] == "unsupported_configuration"
    after = ChatSessionStore(store.root.parent).load_session(sid)
    assert after == before
    assert after["requested_agent_model_id"] == "first"
    assert after["requested_agent_reasoning_effort"] == "low"


def test_managed_model_switch_omitting_effort_clears_unsupported_inherited_effort(tmp_path, monkeypatch):
    store, _controller, session, post, cleanup = _managed_session_server(
        tmp_path, monkeypatch, agent_id="codex", adapter_kind="codex_app_server",
        upstream_mode="chat", model="first", effort="low",
    )
    sid = session["session_id"]
    monkeypatch.setattr("loopx.chat.providers.codex_model_options", lambda *_args, **_kwargs: {
        "options": [
            {"value": "first", "reasoning_efforts": ["low", "high"]},
            {"value": "new-model-high-only", "reasoning_efforts": ["high"]},
        ]
    })
    try:
        status, body = post(f"/api/chat/sessions/{sid}/model-settings", {
            "agent_model_id": "new-model-high-only",
            "expected_agent_id": "codex",
            "if_session_updated_at": session["updated_at"],
        })
        assert status == 200, body
        assert body["session"]["requested_agent_model_id"] == "new-model-high-only"
        assert body["session"]["requested_agent_reasoning_effort"] is None
        after = store.load_session(sid)
        assert after["requested_agent_model_id"] == "new-model-high-only"
        assert after["requested_agent_reasoning_effort"] is None
    finally:
        cleanup()


def test_agent_model_options_session_id_force_refresh_bypasses_oar_cache(tmp_path, monkeypatch):
    from loopx.chat import oar_chat_adapter as adapter

    adapter.clear_oar_model_options_cache()
    _store, _controller, session, post, cleanup = _managed_session_server(
        tmp_path, monkeypatch, agent_id="agy-cli", adapter_kind="oar_runtime",
        upstream_mode="default", model="model-a", effort="high",
    )
    sid = session["session_id"]
    calls = []
    current = {"model": "model-a"}

    def probe(runtime_id, **_kw):
        calls.append((runtime_id, current["model"]))
        return {
            "available": True,
            "models": {"kind": "ok", "models": [
                {"id": current["model"], "displayName": current["model"], "effortLevels": ["low", "high"]},
            ]},
        }

    monkeypatch.setattr(adapter, "default_oar_client", lambda: SimpleNamespace(probe_runtime=probe))
    try:
        status, body = post("/api/chat/agent-model-options", {
            "goal_id": "fixture", "agent_id": "agy-cli", "session_id": sid,
        })
        assert status == 200 and [row["value"] for row in body["model"]["options"]] == ["model-a"]
        assert len(calls) == 1

        current["model"] = "model-b"
        cached_status, cached_body = post("/api/chat/agent-model-options", {
            "goal_id": "fixture", "agent_id": "agy-cli", "session_id": sid,
        })
        assert cached_status == 200 and [row["value"] for row in cached_body["model"]["options"]] == ["model-a"]
        assert len(calls) == 1

        bad_status, bad_body = post("/api/chat/agent-model-options", {
            "goal_id": "fixture", "agent_id": "agy-cli", "session_id": sid, "force_refresh": "bad",
        })
        assert bad_status == 400 and "force_refresh" in bad_body["error"]
        assert len(calls) == 1

        refreshed_status, refreshed_body = post("/api/chat/agent-model-options", {
            "goal_id": "fixture", "agent_id": "agy-cli", "session_id": sid, "force_refresh": True,
        })
        assert refreshed_status == 200 and [row["value"] for row in refreshed_body["model"]["options"]] == ["model-b"]
        assert len(calls) == 2

        after_status, after_body = post("/api/chat/agent-model-options", {
            "goal_id": "fixture", "agent_id": "agy-cli", "session_id": sid,
        })
        assert after_status == 200 and [row["value"] for row in after_body["model"]["options"]] == ["model-b"]
        assert len(calls) == 2
    finally:
        cleanup()
        adapter.clear_oar_model_options_cache()
