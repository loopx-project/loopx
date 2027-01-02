from __future__ import annotations

from contextlib import closing
from loopx.capabilities.native_chat.codex_adapter import failed_request_readback, interrupted_result_readback

import contextlib
import errno
import hashlib
import io
import json
import os
import queue
import stat
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from pathlib import Path

import loopx.chat as chat
import loopx.chat.agent as chat_agent
import loopx.chat.providers as chat_providers
import loopx.chat.runtime as chat_runtime
import pytest


@pytest.mark.parametrize("failure", [
    "deferred", "lost-before", "lost-after", "lost-start", "lost-unbound", "lost-foreign", "dropped-start", "raced-start",
    "lost-close", "lost-reservation", "dropped-reservation", "missing-reservation",
    "full-at-close", "permission", "stop", "identity-space", "journal-space", "journal-busy",
    "append-before", "append-after", "append-close",
])
def test_progress_storage_failure_does_not_replay_or_discard_work(tmp_path, monkeypatch, failure):
    from loopx.chat.store import ChatSessionStore
    from loopx.control_plane import effect_runtime

    store = ChatSessionStore(tmp_path / "runtime")
    sid = store.create_session(goal_id="fixture", agent_id="codex",
        adapter_kind="codex_app_server", upstream_thread_id="saved-thread")["session_id"]
    first, _ = store.create_queued_turn(sid, client_turn_id="original", message="Original request.")
    following, _ = store.create_queued_turn(sid, client_turn_id="following", message="Separate request.")
    runtime = chat_runtime.ChatRuntimeController(store=store, codex_bin="unused")
    initialize = chat_runtime._TurnEventBuffer.__init__
    execute = effect_runtime.effect_runtime_result
    pressure, calls, write_failures = [], [], []

    starts, reservations = [], []

    def with_pressure(method, params, **kwargs):
        if method == "chat.store.transact" and params.get("turn_id") == first["turn_id"]:
            for field in ("changes", "progress"):
                if (params.get(field) or {}).get("upstream_turn_id"):
                    starts.append(params["op"])
        if (pressure and method == "chat.store.transact" and params["op"] == "turn.update"
                and params["turn_id"] == first["turn_id"] and params["changes"].get("status") == "completing"):
            reservations.append(params["changes"])
            if failure == "dropped-reservation" and len(reservations) == 2:
                assert reservations[0] == reservations[1]
                execute(method, params, **kwargs)  # The retry committed, but its reply was lost.
            if failure == "full-at-close":
                raise OSError(errno.ENOSPC, "Synthetic storage failure")
            if failure in {"lost-reservation", "dropped-reservation", "missing-reservation"}:
                if failure == "lost-reservation":
                    execute(method, params, **kwargs)
                raise effect_runtime.EffectRuntimeResponseAmbiguous(method, timeout=10)
        if (pressure and method == "chat.store.transact" and params["op"] == "turn.checkpoint_progress"
                and params["turn_id"] == first["turn_id"]):
            write_failures.append(params["force"])
            if failure.endswith("-reservation"):
                return execute(method, params, **kwargs) if params["force"] else {"deferred": True}
            if failure == "lost-close" and not params["force"]:
                return {"deferred": True}
            if failure in {"dropped-start", "raced-start"}:
                if len(write_failures) == 1:
                    raise effect_runtime.EffectRuntimeResponseAmbiguous(method, timeout=10)
                if failure == "raced-start":
                    execute(method, {**params, "progress": {**params["progress"], "upstream_turn_id": "other"}}, **kwargs)
                    return execute(method, params, **kwargs)
                if params["force"]:
                    execute(method, params, **kwargs)
                    raise effect_runtime.EffectRuntimeResponseAmbiguous(method, timeout=10)
                return execute(method, params, **kwargs)
            if failure.startswith("lost-"):
                if failure == "lost-foreign":
                    params["progress"] = {**params["progress"], "upstream_turn_id": "another"}
                if failure not in {"lost-before", "lost-unbound"}:
                    execute(method, params, **kwargs)
                raise effect_runtime.EffectRuntimeResponseAmbiguous(method, timeout=10)
            if failure == "permission" or params["force"]:
                raise OSError(errno.EACCES if failure == "permission" else errno.ENOSPC, "Synthetic storage failure")
            return {"deferred": True}
        if pressure and method == "chat.store.transact" and params["op"] == "event.append_batch":
            if failure == "append-close":
                if params["defer_if_busy"]:
                    raise effect_runtime.EffectRuntimeLockTimeout("busy", diagnostic_code="mutation_lock_timeout")
                pressure.clear()
            if failure.startswith("append-"):
                if failure != "append-before":
                    execute(method, params, **kwargs)
                raise effect_runtime.EffectRuntimeResponseAmbiguous(method, timeout=10)
            if failure == "journal-busy":
                raise effect_runtime.EffectRuntimeLockTimeout("busy", diagnostic_code="mutation_lock_timeout")
            if failure == "journal-space":
                raise OSError(errno.ENOSPC, "Synthetic storage failure")
        return execute(method, params, **kwargs)

    def initialize_immediately(self, **kwargs):
        # Deliver the fault to the synchronous progress path, not the periodic flusher.
        initialize(self, **kwargs, metadata_checkpoint_interval_sec=0, event_flush_interval_sec=60)

    class Adapter:
        upstream_thread_id = "saved-thread"

        def capabilities(self):
            return {}

        def healthcheck(self):
            return True

        def interrupt_turn(self):
            pass

        def close_session(self):
            pass

        def start_turn(self, message, event_sink):
            calls.append(message)
            if failure in {"identity-space", "lost-start", "lost-unbound", "lost-foreign", "dropped-start", "raced-start"} and len(calls) == 1:
                pressure.append(True)
            try:
                event_sink("turn.started", {"upstream_turn_id": "native-" + str(len(calls))})
            finally:
                pressure.clear()
            if len(calls) == 1:
                pressure.append(True)
                try:
                    for step in range(3):
                        event_sink("agent.phase", {"phase": "working", "label": f"Step {step}"})
                    if failure == "stop":
                        store.begin_turn_interrupt(sid, first["turn_id"], expected_statuses={"running"})
                finally:
                    if not failure.endswith(("-close", "-reservation")):
                        pressure.clear()
            return {"message": "Full original answer." if len(calls) == 1 else "Separate answer."}

    adapter = Adapter()
    monkeypatch.setattr(effect_runtime, "effect_runtime_result", with_pressure)
    monkeypatch.setattr(chat_runtime._TurnEventBuffer, "__init__", initialize_immediately)
    monkeypatch.setattr(runtime, "_ensure_adapter", lambda *args, **kwargs: adapter)
    try:
        # Use the real filesystem, atomic rename, managed claim and runtime worker.
        if failure == "stop":
            assert store.claim_next_queued_turn(sid)["turn_id"] == first["turn_id"]
            runtime._run_turn(session_id=sid, turn_id=first["turn_id"],
                message=first["message"], attachments=[], adapter=adapter)
        else:
            runtime._drain_session_queue(session_id=sid, work_dir=tmp_path, objective="Research")
        result = store.load_turn(sid, first["turn_id"])
        events = store.events_after(sid, first["turn_id"], None)
        assert write_failures
        if failure.endswith("-reservation"):
            assert len(reservations) == (1 if failure == "lost-reservation" else 2)
        if failure in {"dropped-start", "lost-close", "lost-reservation", "dropped-reservation", "deferred", "lost-before",
                       "lost-after", "lost-start", "journal-busy", "append-before", "append-after"}:
            attempts = 2 if failure == "dropped-start" else 1
            assert write_failures == ([True] * attempts if failure in {"lost-start", "dropped-start"} else []) + [False] * 3
            assert starts == ["turn.checkpoint_progress"] * attempts
            assert result["upstream_turn_id"] == "native-1"
            assert result["first_event_at"] is not None
            assert result["status"] == "completed"
            assert result["response"]["message"] == "Full original answer."
            assert result["error"] is None
            assert [e["payload"]["label"] for e in events if e["kind"] == "agent.phase"] == [f"Step {i}" for i in range(3)]
            assert not any(e["kind"] == "turn.failed" for e in events)
            independent = ChatSessionStore(tmp_path / "runtime", startup_maintenance=False)
            assert independent.load_turn(sid, first["turn_id"])["response"] == result["response"]
            assert [m["text"] for m in independent.messages(sid) if m["role"] == "agent"] == [
                "Full original answer.", "Separate answer."]
        elif failure == "stop":
            assert result["status"] == "interrupting"
            assert result["response"] is None
            assert not any(e["kind"] in {"turn.completed", "turn.failed"} for e in events)
        else:
            assert result["status"] == "failed"
            assert result["response"] is None
            assert result["error_code"] == "runtime_error"
            if failure == "raced-start":
                assert result["upstream_turn_id"] == "other"
                assert len(starts) == 2
            elif failure in {"lost-unbound", "lost-foreign", "missing-reservation", "append-close"}:
                assert write_failures[-1] == (failure in {"lost-unbound", "lost-foreign"})
                assert "no verifiable response" in result["error"]
            else:
                assert "Synthetic storage failure" in result["error"]
        if failure == "stop":
            assert calls == ["Original request."]
            assert store.load_turn(sid, following["turn_id"])["status"] == "queued"
        else:
            assert calls == ["Original request.", "Separate request."]
            assert store.load_turn(sid, following["turn_id"])["status"] == "completed"
    finally:
        pressure.clear()
        runtime.close()


@pytest.mark.parametrize("failure_kind", ["agent", "timeout", "runtime"])
@pytest.mark.parametrize("control_unavailable", [False, True])
def test_failed_worker_preserves_original_error_and_drains_followup(tmp_path, monkeypatch, failure_kind, control_unavailable):
    from loopx.chat.store import ChatSessionStore
    from loopx.control_plane import chat_turn_acceptance
    from loopx.control_plane.effect_runtime import EffectRuntimeResponseAmbiguous

    store = ChatSessionStore(tmp_path / "chat")
    sid = store.create_session(goal_id="fixture", agent_id="codex",
        adapter_kind="codex_app_server", upstream_thread_id="saved-thread")["session_id"]
    first, _ = store.create_queued_turn(sid, client_turn_id="original", message="Keep original request.")
    following, _ = store.create_queued_turn(sid, client_turn_id="following", message="Independent follow-up.")
    runtime = chat_runtime.ChatRuntimeController(store=store, codex_bin="unused")
    calls, failed = [], []
    allowed = chat_turn_acceptance.managed_turn_execution_allowed

    def checked(session, turn):
        if control_unavailable and failed and turn["turn_id"] == first["turn_id"]:
            raise EffectRuntimeResponseAmbiguous("chat.turn.execution_allowed", timeout=10)
        return allowed(session, turn)

    class Adapter:
        upstream_thread_id = "saved-thread"

        def capabilities(self):
            return {}

        def healthcheck(self):
            return True

        def interrupt_turn(self):
            pass

        def close_session(self):
            pass

        def start_turn(self, message, event_sink):
            calls.append(message)
            event_sink("turn.started", {"upstream_turn_id": "native-" + str(len(calls))})
            if len(calls) == 1:
                failed.append(True)
                if failure_kind == "runtime":
                    raise ValueError("Original provider failure.")
                error = chat_agent.CodexChatTimeoutError if failure_kind == "timeout" else chat_agent.CodexChatAgentError
                raise error("Original provider failure.", gate=None, error_code="response_timeout" if failure_kind == "timeout" else "upstream_transport_failure")
            return {"message": "Follow-up completed."}

    adapter = Adapter()
    monkeypatch.setattr(chat_turn_acceptance, "managed_turn_execution_allowed", checked)
    monkeypatch.setattr(runtime, "_ensure_adapter", lambda *a, **kw: adapter)
    with closing(runtime):
        runtime._drain_session_queue(session_id=sid, work_dir=tmp_path, objective="Research")
        result = store.load_turn(sid, first["turn_id"])
        assert result["status"] == ("timed_out" if failure_kind == "timeout" else "failed")
        assert result["error"] == "Original provider failure."
        assert result["error_code"] == {"agent": "upstream_transport_failure", "timeout": "response_timeout", "runtime": "runtime_error"}[failure_kind]
        assert store.load_turn(sid, following["turn_id"])["status"] == "completed"
        assert store.load_session(sid)["active_turn_id"] is None
        assert calls == ["Keep original request.", "Independent follow-up."]
        assert sum(row["kind"] == "turn.failed" for row in store.events_after(sid, first["turn_id"], None)) == 1
        assert [row["text"] for row in store.messages(sid) if row["role"] == "error"] == ["Original provider failure."]


def test_transport_retry_refuses_unavailable_control_without_sending(tmp_path, monkeypatch):
    from loopx.chat.store import ChatSessionStore
    from loopx.control_plane import chat_turn_acceptance
    from loopx.control_plane.effect_runtime import EffectRuntimeResponseAmbiguous

    store = ChatSessionStore(tmp_path / "chat")
    sid = store.create_session(goal_id="fixture", agent_id="codex",
        adapter_kind="codex_app_server", upstream_thread_id="saved-thread")["session_id"]
    turn, _ = store.create_turn(sid, client_turn_id="original", message="Keep original request.")
    runtime = chat_runtime.ChatRuntimeController(store=store, codex_bin="unused")
    adapter = SimpleNamespace(healthcheck=lambda: True)
    runtime.adapters[sid] = adapter

    def unavailable(*args):
        raise EffectRuntimeResponseAmbiguous("chat.turn.execution_allowed", timeout=10)

    monkeypatch.setattr(chat_turn_acceptance, "managed_turn_execution_allowed", unavailable)
    try:
        assert not runtime._prepare_transport_retry(sid, turn["turn_id"], adapter, {}, {"serverOverloaded": {}})
        assert not any(row["kind"] == "transport.retry_planned" for row in store.events_after(sid, turn["turn_id"], None))
        assert store.load_turn(sid, turn["turn_id"]) == turn
    finally:
        runtime.adapters.clear()
        runtime.close()


@pytest.mark.parametrize("status", ["interrupting", "completed"])
@pytest.mark.parametrize("failure_kind", ["agent", "timeout", "runtime"])
def test_late_provider_failure_preserves_concurrent_stop_or_completion(tmp_path, monkeypatch, status, failure_kind):
    from loopx.chat.store import ChatSessionStore
    from loopx.control_plane import chat_turn_acceptance
    from loopx.control_plane.effect_runtime import EffectRuntimeResponseAmbiguous

    store = ChatSessionStore(tmp_path / "chat")
    sid = store.create_session(goal_id="fixture", agent_id="codex",
        adapter_kind="codex_app_server", upstream_thread_id="saved-thread")["session_id"]
    turn, _ = store.create_turn(sid, client_turn_id="original", message="Keep original request.")
    runtime = chat_runtime.ChatRuntimeController(store=store, codex_bin="unused")
    allowed = chat_turn_acceptance.managed_turn_execution_allowed
    preserved, effects = [], []

    def checked(session, current):
        if preserved:
            raise EffectRuntimeResponseAmbiguous("chat.turn.execution_allowed", timeout=10)
        return allowed(session, current)

    def fail(message, event_sink):
        if status == "interrupting":
            store.begin_turn_interrupt(sid, turn["turn_id"], expected_statuses={"starting", "running"})
        else:
            store.update_turn(sid, turn["turn_id"], status="completing", response={"message": "Saved answer."})
            store.finalize_managed_turn_completion(sid, turn["turn_id"])
        preserved.append((store.session_snapshot(sid), store.load_turn(sid, turn["turn_id"])))
        if failure_kind == "runtime":
            raise ValueError("Late error.")
        error = chat_agent.CodexChatTimeoutError if failure_kind == "timeout" else chat_agent.CodexChatAgentError
        raise error("Late error.", gate=None)

    adapter = SimpleNamespace(upstream_thread_id="saved-thread", start_turn=fail,
        healthcheck=lambda: True, interrupt_turn=lambda: effects.append("cancel"))
    monkeypatch.setattr(chat_turn_acceptance, "managed_turn_execution_allowed", checked)
    with closing(runtime):
        runtime._run_turn(session_id=sid, turn_id=turn["turn_id"], message=turn["message"], attachments=[], adapter=adapter)
        after, (before, original_turn) = store.session_snapshot(sid), preserved[0]
        # Closing the event buffer finishes activity timestamps, not ownership.
        for view in (before, after):
            for field in ("updated_at", "last_activity_at"):
                view["session"].pop(field)
            if view["active_turn"] is not None:
                for field in ("first_event_at", "last_activity_at"):
                    view["active_turn"].pop(field)
        assert after == before
        observed_turn = store.load_turn(sid, turn["turn_id"])
        for record in (original_turn, observed_turn):
            for field in ("first_event_at", "last_activity_at"):
                record.pop(field)
        assert observed_turn == original_turn
        assert not effects
        assert not any(row["kind"] == "turn.failed" for row in store.events_after(sid, turn["turn_id"], None))


@pytest.mark.parametrize("mode", ["chat", "execution", "structured", "review"])
def test_native_turn_preserves_operator_material(monkeypatch, tmp_path, mode):
    material = "  修复下面的代码，保留字面值：\r\n```python\r\nif ready:\r\n\tprint('a  b')\r\n```\n\nname:\u00a0value  \n"
    session = chat_agent.CodexChatAgentSession(
        process=SimpleNamespace(poll=lambda: None), messages=queue.Queue(),
        thread_id="material-thread", work_dir=tmp_path,
        execution_mode=mode in {"execution", "structured"}, read_only_review=mode == "review",
    )
    sent = []

    def write(packet):
        assert packet["method"] == "turn/start"
        sent.append(packet["params"])
        session.messages.put({"id": packet["id"], "result": {"turn": {"id": "material-turn"}}})
        session.messages.put({"method": "item/completed", "params": {"item": {
            "type": "agentMessage", "phase": "final_answer", "text": '{"answer":"received"}'}}})
        session.messages.put({"method": "turn/completed", "params": {"turn": {"status": "completed"}}})

    monkeypatch.setattr(session, "_write", write)
    session.send(material, output_schema={"type": "object"} if mode == "structured" else None)
    prompt = sent[0]["input"][0]["text"]
    if mode == "structured":
        assert prompt == material
    else:
        request, separator, footer = prompt.rpartition("\n\nAfter the visible answer,")
        assert separator and request.endswith(material)
        assert footer.endswith(chat_agent.CHAT_REVIEW_CLOSE_TAG)
    if mode == "review":
        assert "do not re-execute" in prompt
    for blank in ["", " \r\n\t\u00a0"]:
        with pytest.raises(ValueError, match="user message is required"):
            session.send(blank)
    assert len(sent) == 1


@pytest.mark.parametrize("fault", [None, "active", "completed", "final", "missing-phase", "correction",
    "unknown", "foreign", "duplicate", "live-tool", "late-items", "late-turn", "dynamic-tool", "live-dynamic-tool", "later-completed",
    "image-view", "moving-image-view", "unknown-image-view", "image-without-effect"])
def test_interrupted_result_review_requires_stable_full_inventory_without_final_or_live_effects(tmp_path, monkeypatch, fault):
    session = chat_agent.CodexChatAgentSession(process=SimpleNamespace(poll=lambda: None),
        messages=queue.Queue(), thread_id="original", work_dir=tmp_path, response_timeout_sec=.2)
    calls = []
    turns_read = items_read = 0

    def write(packet):
        nonlocal turns_read, items_read
        method, params = packet["method"], packet["params"]
        calls.append(method)
        assert params["threadId"] == "original"
        if method == "thread/turns/list":
            turns_read += 1
            rows = [{"id": "later", "status": "inProgress" if fault == "active" else "completed"},
                {"id": "interrupted", "status": "completed" if fault == "completed" else "interrupted"}]
            if fault == "late-turn" and turns_read > 1:
                rows.append({"id": "new", "status": "inProgress"})
            if fault == "later-completed" and turns_read > 2:
                rows.append({"id": "other-completed", "status": "completed"})
            result = {"data": rows}
        else:
            assert method == "thread/items/list"
            if not params.get("cursor"):
                items_read += 1
                rows = [{"turnId": "interrupted", "item": {"id": "user", "type": "userMessage"}}]
                result = {"data": rows, "nextCursor": "second"}
            else:
                item = {"id": "effect", "type": "fileChange", "status": "completed"}
                item.update({"type": "futureItem"} if fault == "unknown" else
                    {"id": "user"} if fault == "duplicate" else
                    {"status": "inProgress"} if fault == "live-tool" else {})
                if fault in {"dynamic-tool", "live-dynamic-tool"}:
                    item.update(type="dynamicToolCall", status="completed" if fault == "dynamic-tool" else "inProgress")
                rows = [{"turnId": "foreign" if fault == "foreign" else "interrupted", "item": item},
                    {"turnId": "interrupted", "item": {"id": "comment", "type": "agentMessage", "phase": "commentary"}}]
                if fault in {"image-view", "moving-image-view", "unknown-image-view", "image-without-effect"}:
                    rows.append({"turnId": "interrupted", "item": {"id": "image",
                        "type": "futureImageView" if fault == "unknown-image-view" else "imageView",
                        "path": "/synthetic/changed.png" if fault == "moving-image-view" and items_read > 1
                        else "/synthetic/figure.png"}})
                    if fault == "image-without-effect":
                        rows.pop(0)
                if fault in {"final", "missing-phase", "correction"} or fault == "late-items" and items_read > 1:
                    rows.append({"turnId": "interrupted", "item": {"id": "extra",
                        "type": "userMessage" if fault == "correction" else "agentMessage",
                        **({} if fault == "missing-phase" else {"phase": "final_answer"})}})
                result = {"data": rows}
        session.messages.put({"id": packet["id"], "result": result})

    monkeypatch.setattr(session, "_write", write)
    proof = interrupted_result_readback(session, "interrupted")
    if fault in {None, "dynamic-tool", "later-completed", "image-view"}:
        digest = proof.pop("native_inventory_sha256")
        assert len(digest) == 64 and set(digest) <= set("0123456789abcdef")
        assert proof == {"thread_id": "original", "turn_id": "interrupted", "read_only_review": True,
            "no_final_answer": True, "effects_observed": True}
        assert turns_read == items_read == 2
        if fault == "later-completed":
            assert interrupted_result_readback(session, "interrupted")["native_inventory_sha256"] == digest
    else:
        assert proof is None
    assert set(calls) <= {"thread/turns/list", "thread/items/list"}


@pytest.mark.parametrize("background", [False, True])
@pytest.mark.parametrize("metadata", [False, True])
def test_result_review_enforces_workspace_read_profile_on_the_original_thread_and_home(monkeypatch, tmp_path, background, metadata):
    context = {"kind": "project_workspace", "project_ref": "a" * 24, "workspace_path": str(tmp_path),
        "audience": "bound_owner", "grant": "workspace_write", "binding_id": "b" * 24,
        "source_ref": "c" * 24, "provider_ref": "d" * 24, "operator_ref": "e" * 24}
    if metadata:
        context = {**context, "kind": "bound_steward", "grant": "portfolio_read", "goal_ids": []}
    options = {"metadata_review_context" if metadata else "project_context": context}
    profile = "loopx_workspace_only_read"
    process = _FakeAppServerProcess(config_response={"config": {"features": {"apps": True},
        "mcp_servers": {"private_tool": {"command": "sensitive"}, "loopx_public_source_read": {"enabled": True}}}},
        thread_response={"thread": {"id": "thread-loopx-chat"},
            "activePermissionProfile": {"id": profile}, "runtimeWorkspaceRoots": [str(tmp_path)]})
    process.stdout = io.StringIO(process.stdout.getvalue() + json.dumps({"id": 5, "result": {"data":
        [{"itemId": "command", "processId": "still-running"}] if background else []}}) + "\n")
    binary = tmp_path / "native-codex"
    launched = []
    real_which, real_popen = chat_agent.shutil.which, chat_agent.subprocess.Popen
    monkeypatch.setattr(chat_agent.shutil, "which", lambda name: str(binary) if name == "codex" else real_which(name))
    def popen(command, *a, **kw):
        if command[0] != str(binary):
            return real_popen(command, *a, **kw)
        launched.append(kw["env"])
        return process
    monkeypatch.setattr(chat_agent.subprocess, "Popen", popen)
    monkeypatch.setenv("LOOPX_CHAT_PUBLIC_SOURCE_READ", "on")
    monkeypatch.setenv("PRIVATE_FIXTURE_TOKEN", "not-for-tools")
    home = tmp_path / "original-home"
    if background:
        with pytest.raises(chat_agent.CodexChatAgentError, match="still has background work"):
            chat_agent.CodexChatAgentSession.start(codex_bin="codex", work_dir=tmp_path,
                goal_id=None, objective="project", **options, codex_home=home,
                resume_thread_id="thread-loopx-chat", read_only_review=True, model="synthetic", reasoning_effort="high")
        assert process.returncode == 0
        assert not any(json.loads(line).get("method") == "turn/start" for line in process.stdin.getvalue().splitlines())
        return
    session = chat_agent.CodexChatAgentSession.start(codex_bin="codex", work_dir=tmp_path,
        goal_id=None, objective="project", **options, codex_home=home,
        resume_thread_id="thread-loopx-chat", read_only_review=True, model="synthetic", reasoning_effort="high")
    with closing(session):
        sent = []
        def request(method, params, **_kw):
            assert method == "turn/start"
            sent.append(params)
            return {"turn": {"id": "review"}}
        events = iter([
            {"method": "item/agentMessage/delta", "params": {"delta": "Verified existing result."}},
            {"method": "turn/completed", "params": {"turn": {"id": "review", "status": "completed"}}},
        ])
        monkeypatch.setattr(session, "_request", request)
        monkeypatch.setattr(session, "_next_event", lambda **_kw: next(events))
        session.send("Integrate the original material.")
        packets = [json.loads(line) for line in process.stdin.getvalue().splitlines()]
        resume = next(p["params"] for p in packets if p.get("method") == "thread/resume")
        config = resume["config"]
        assert launched[0]["CODEX_HOME"] == str(home) and "PRIVATE_FIXTURE_TOKEN" not in launched[0]
        assert resume["threadId"] == "thread-loopx-chat" and resume["permissions"] == profile
        assert "dynamicTools" not in resume and session.project_context == (None if metadata else context)
        assert config["features"] == {"apps": False, "multi_agent": False, "multi_agent_v2": False,
            **({"shell_tool": False, "apply_patch_freeform": False} if metadata else {})}
        assert resume["runtimeWorkspaceRoots"] == [str(tmp_path)]
        assert all(value == {"enabled": False} for value in config["mcp_servers"].values())
        policy = config["permissions"][profile]
        assert policy["filesystem"][":workspace_roots"] == {".": "read"} and policy["network"]["enabled"] is False
        turn = sent[0]
        assert turn["permissions"] == profile
        assert session.metadata_review == metadata
        if not metadata:
            assert "do not re-execute" in turn["input"][0]["text"]


def test_silent_event_reader_releases_dispatch_fence_for_control_receipt(tmp_path, monkeypatch):
    session = chat_agent.CodexChatAgentSession(process=SimpleNamespace(poll=lambda: None),
        messages=queue.Queue(), thread_id="synthetic-thread", work_dir=tmp_path)
    arrived, errors = [], []

    def events():
        try:
            arrived.append(session._next_event(deadline=time.monotonic() + 3))
        except Exception as exc:
            errors.append(exc)

    # The response arrives without an agent event, just like a silent native
    # Goal stop/read. It must reach its waiter before the event stream ends.
    monkeypatch.setattr(session, "_write", lambda packet: session.messages.put(
        {"id": packet["id"], "result": {"goal": {"status": "active"}}}))
    reader = threading.Thread(target=events)
    reader.start()
    try:
        time.sleep(.05)
        started = time.monotonic()
        assert session._request("thread/goal/get", {"threadId": session.thread_id})["goal"]["status"] == "active"
        assert time.monotonic() - started < 1
    finally:
        session.messages.put({"method": "turn/completed", "params": {"turnId": "original"}})
        reader.join(timeout=4)
    assert not errors and arrived == [{"method": "turn/completed", "params": {"turnId": "original"}}]


@pytest.mark.parametrize("reply_kind", ["success", "rejected", "legacy-catalog"])
def test_routed_control_receipt_wakes_before_reader_releases_dispatch_fence(
    tmp_path, monkeypatch, reply_kind,
):
    session = chat_agent.CodexChatAgentSession(process=SimpleNamespace(poll=lambda: None),
        messages=queue.Queue(), thread_id="synthetic-thread", work_dir=tmp_path,
        response_timeout_sec=.06)
    reading, release_reader = threading.Event(), threading.Event()
    original_next, original_route = session._next_message, session._route_response
    errors = []

    def next_message(**kwargs):
        reading.set()  # _next_event already owns the real dispatch fence.
        return original_next(**kwargs)

    def route(message):
        routed = original_route(message)
        if routed:
            # A quiet reader can retain the fence after routing the receipt.
            # No later model event should be needed to finish this RPC.
            assert release_reader.wait(2)
        return routed

    def events():
        try:
            session._next_event(deadline=time.monotonic() + 3)
        except Exception as exc:
            errors.append(exc)

    monkeypatch.setattr(session, "_next_message", next_message)
    monkeypatch.setattr(session, "_route_response", route)
    reply = {"result": {"data": []}}
    if reply_kind == "rejected":
        reply = {"error": {"message": "rejected"}}
    elif reply_kind == "legacy-catalog":
        reply = {"error": {"message": "model_catalog_json missing field base_instructions"}}
    monkeypatch.setattr(session, "_write", lambda packet: session.messages.put(
        {"id": packet["id"], **reply}))
    reader = threading.Thread(target=events)
    reader.start()
    try:
        assert reading.wait(1)
        if reply_kind == "legacy-catalog":
            with pytest.raises(chat_agent._LegacyModelCatalogSchemaError):
                session._request("thread/resume", {"threadId": session.thread_id})
        elif reply_kind == "rejected":
            with pytest.raises(chat_agent.CodexChatAgentError, match="rejected"):
                session._request("thread/turns/list", {"threadId": session.thread_id})
        else:
            assert session._request("thread/turns/list", {"threadId": session.thread_id}) == {"data": []}
        assert not release_reader.is_set() and not session._response_waiters
    finally:
        release_reader.set()
        session.messages.put({"method": "turn/completed", "params": {"turnId": "original"}})
        reader.join(timeout=4)
    assert not errors and not reader.is_alive()


class _FakeAppServerProcess:
    def __init__(self, *, config_response=None, model_provider=None, thread_id="thread-loopx-chat", thread_response=None) -> None:
        responses = [
            {"id": 1, "result": {"serverInfo": {"name": "fake-codex"}}},
            {"id": 2, "result": thread_response or {"thread": {"id": thread_id}}},
        ]
        responses.insert(1, {"id": 3, "result": config_response if config_response is not None else {"config": {}}})
        if model_provider is not None:
            responses[-1]["result"]["modelProvider"] = model_provider
        self.stdin = io.StringIO()
        self.stdout = io.StringIO(
            "".join(json.dumps(response) + "\n" for response in responses)
        )
        self.returncode: int | None = None

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.returncode = 0

    def wait(self, timeout: float | None = None) -> int:
        return 0

    def kill(self) -> None:
        self.returncode = -1


def _stub_app_server_process(monkeypatch, process, *, launched=None):
    # Limit host stubs to this adapter. Effect's lazy Node discovery/launch must
    # keep real stdlib modules even when this case is the worker's first call.
    monkeypatch.setattr(chat_agent, "shutil", SimpleNamespace(**{
        **vars(chat_agent.shutil), "which": lambda _: "codex"}))
    def popen(*args, **kwargs):
        if launched is not None:
            launched.append(kwargs)
        return process

    monkeypatch.setattr(chat_agent, "subprocess", SimpleNamespace(**{
        **vars(chat_agent.subprocess), "Popen": popen}))


@pytest.mark.parametrize("method", ["initialize", "thread/resume", "turn/start"])
def test_no_default_executor_deadline_during_admission_or_ack(tmp_path, monkeypatch, method):
    from loopx.extensions import process_runtime

    process = _FakeAppServerProcess()
    session = chat_agent.CodexChatAgentSession(
        process=process, messages=queue.Queue(), thread_id="original", work_dir=tmp_path)
    clock = SimpleNamespace(now=0.0)
    monkeypatch.setattr(chat_agent, "time", SimpleNamespace(monotonic=lambda: clock.now))

    monkeypatch.setattr(process_runtime, "time", chat_agent.time)

    @contextlib.contextmanager
    def admit():
        clock.now += 100
        yield

    class DelayedPeer(io.StringIO):
        def flush(self):
            clock.now += 100
            session.messages.put({"id": json.loads(self.getvalue())["id"], "result": {"ok": True}})

    process.stdin = DelayedPeer()
    guard = admit if method == "turn/start" else None
    assert session._request(method, {}, write_guard=guard) == {"ok": True}
    assert [json.loads(line)["method"] for line in process.stdin.getvalue().splitlines()] == [method]
    assert not session._response_waiters and process.poll() is None


@pytest.mark.parametrize("phase", ["write", "flush"])
def test_guarded_native_request_keeps_original_send_and_response_budget(tmp_path, phase):
    process = _FakeAppServerProcess()
    session = chat_agent.CodexChatAgentSession(
        process=process, messages=queue.Queue(), thread_id="original-thread", work_dir=tmp_path,
        response_timeout_sec=3, _launch_guard=contextlib.nullcontext,
    )
    release = threading.Event()

    class SlowInput(io.StringIO):
        def write(self, text):
            if phase == "write":
                assert release.wait(timeout=4)
            return super().write(text)

        def flush(self):
            if phase == "flush":
                assert release.wait(timeout=4)
            packet = json.loads(self.getvalue())
            session.messages.put({"id": packet["id"], "result": {"threadId": "original-thread"}})

    process.stdin = SlowInput()
    timer = threading.Timer(1.2, release.set)
    timer.start()
    try:
        result = session._request("turn/start", {"threadId": "original-thread", "text": "完整☃"})
        assert result == {"threadId": "original-thread"}
        assert process.poll() is None
        assert json.loads(process.stdin.getvalue())["params"]["text"] == "完整☃"
        assert session._response_waiters == {}
    finally:
        release.set()
        timer.join(timeout=2)


def test_slow_native_reader_accepts_complete_unicode_with_original_deadline(tmp_path):
    ready = tmp_path / "ready"
    peer = (
        "import json,sys,time\nfrom pathlib import Path\n"
        f"Path({str(ready)!r}).touch()\n"
        "time.sleep(1.2)\nrow=json.loads(sys.stdin.readline())\n"
        "text=row['params']['text']\n"
        "print(json.dumps({'id':row['id'],'result':{'threadId':row['params']['threadId'],"
        "'complete':text == '完整☃' * (1024 * 1024)}}),flush=True)\n"
        "sys.stdin.read()\n"
    )
    process = subprocess.Popen(
        [sys.executable, "-c", peer], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, text=True, encoding="utf-8", start_new_session=os.name == "posix",
        creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if os.name == "nt" else 0,
    )
    session = chat_agent.CodexChatAgentSession(
        process=process, messages=queue.Queue(), thread_id="original-thread", work_dir=tmp_path,
        response_timeout_sec=3, process_tree_owned=True, _launch_guard=contextlib.nullcontext,
    )

    def read_response():
        line = process.stdout.readline()
        session.messages.put(json.loads(line) if line else EOFError())

    reader = threading.Thread(target=read_response, daemon=True)
    reader.start()
    try:
        deadline = time.monotonic() + 5
        while not ready.exists() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(.01)
        assert ready.exists()
        result = session._request("turn/start", {
            "threadId": "original-thread", "text": "完整☃" * (1024 * 1024),
        })
        assert result == {"threadId": "original-thread", "complete": True}
        assert process.poll() is None and session._response_waiters == {}
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=2)
        reader.join(timeout=2)
        assert not reader.is_alive()
        for writer in threading.enumerate():
            if writer.name == "loopx-native-stdin-writer":
                writer.join(timeout=2)
                assert not writer.is_alive()
        process.stdin.close()
        process.stdout.close()


@pytest.mark.parametrize("resume", [False, True])
def test_managed_chat_materializes_only_new_threads_without_a_turn(monkeypatch, tmp_path, resume):
    process = _FakeAppServerProcess()
    if not resume:
        process.stdout = io.StringIO(process.stdout.getvalue() + json.dumps({
            "id": 3, "result": {},
        }) + "\n")
    monkeypatch.setattr(chat_agent.shutil, "which", lambda _: "codex")
    monkeypatch.setattr(chat_agent.subprocess, "Popen", lambda *a, **k: process)
    adapter = chat_runtime.CodexAppServerAdapter.start(
        codex_bin="codex", work_dir=tmp_path, goal_id="fixture", objective="Chat",
        resume_thread_id="thread-loopx-chat" if resume else None,
    )
    try:
        requests = [json.loads(line) for line in process.stdin.getvalue().splitlines()]
        names = [row for row in requests if row["method"] == "thread/name/set"]
        assert names == ([] if resume else [{
            "method": "thread/name/set", "id": 3,
            "params": {"threadId": "thread-loopx-chat", "name": "LoopX Chat"},
        }])
        assert adapter.upstream_thread_id == "thread-loopx-chat"
        assert not any(row["method"] in {"turn/start", "thread/fork"} for row in requests)
        assert [row["method"] for row in requests].count(
            "thread/resume" if resume else "thread/start") == 1
    finally:
        adapter.close_session()


def test_failed_empty_thread_materialization_closes_without_publishing_or_replaying(monkeypatch, tmp_path):
    from loopx.chat.store import ChatSessionStore

    process = _FakeAppServerProcess()
    process.stdout = io.StringIO(process.stdout.getvalue() + json.dumps({
        "id": 3, "error": {"code": -32603, "message": "private provider detail"},
    }) + "\n")
    real_which, real_popen = chat_agent.shutil.which, chat_agent.subprocess.Popen
    monkeypatch.setattr(chat_agent.shutil, "which", lambda name: "codex" if name == "codex" else real_which(name))
    launches = []
    monkeypatch.setattr(chat_agent.subprocess, "Popen", lambda command, *a, **k:
        (launches.append(command) or process) if command[0] == "codex" else real_popen(command, *a, **k))
    store = ChatSessionStore(tmp_path)
    controller = chat_runtime.ChatRuntimeController(store=store, codex_bin="codex")
    monkeypatch.setattr(controller, "capabilities", lambda: [{"agent_id": "codex", "available": True}])
    with closing(controller):
        with pytest.raises(chat_agent.CodexChatAgentError, match="rejected thread/name/set") as caught:
            controller.open_session(goal_id="loopx-manager", agent_id="codex", work_dir=tmp_path,
                                    objective="Chat", mode="new", channel_id="manager")
        assert "private provider detail" not in str(caught.value)
        assert store.list_sessions() == []
        assert controller.adapters == {}
        assert len(launches) == 1 and process.returncode == 0
        methods = [json.loads(line)["method"] for line in process.stdin.getvalue().splitlines()]
        assert methods.count("thread/start") == 1
        assert not set(methods) & {"thread/resume", "thread/fork", "turn/start"}


@pytest.mark.parametrize("reported", [None, "fixture-model"])
def test_requested_model_is_not_reported_as_observed_without_native_readback(tmp_path, monkeypatch, reported):
    from loopx.chat.runtime import CodexAppServerAdapter
    response = {"thread": {"id": "model-readback"}, **({"model": reported} if reported else {})}
    process = _FakeAppServerProcess(thread_response=response)
    monkeypatch.setattr(chat_agent.shutil, "which", lambda _: "codex")
    monkeypatch.setattr(chat_agent.subprocess, "Popen", lambda *a, **k: process)
    session = chat_agent.CodexChatAgentSession.start(codex_bin="codex", work_dir=tmp_path,
        goal_id="fixture", objective="Read configuration.", model="fixture-model")
    with closing(session):
        assert session.model == "fixture-model"  # The request remains explicit for execution.
        assert CodexAppServerAdapter(session).current_model_id == reported
        assert not any(json.loads(line).get("method") == "turn/start" for line in process.stdin.getvalue().splitlines())


def _native_control_clock(monkeypatch):
    # Native replies are synchronous; advance the clock when the control loop waits.
    clock = SimpleNamespace(now=0.0)

    def sleep(seconds):
        clock.now += seconds

    monkeypatch.setattr(chat_agent, "time", SimpleNamespace(monotonic=lambda: clock.now, sleep=sleep))
    return clock


def _stop_server(tmp_path, monkeypatch, *, failure=None):
    session = chat_agent.CodexChatAgentSession(process=SimpleNamespace(poll=lambda: None),
        messages=queue.Queue(), thread_id="stop-thread", work_dir=tmp_path,
        response_timeout_sec=.3)
    _native_control_clock(monkeypatch)
    state = {"status": "inProgress", "calls": [], "terminals": [
        {"itemId": "old-command", "processId": "old-pty"},
        {"itemId": "current-command", "processId": "current-pty"},
        {"itemId": "late-command", "processId": "late-pty"},
    ]}

    def write(packet):
        method, params = packet["method"], packet["params"]
        state["calls"].append((method, params))
        assert params["threadId"] == "stop-thread"
        if failure == method:
            session.messages.put({"id": packet["id"], "error": {"message": "rejected"}})
            return
        if method == "thread/turns/list":
            result = {"data": [{"id": "current-turn", "status": state["status"]}]}
        elif method == "turn/interrupt":
            assert params["turnId"] == "current-turn"
            state["status"] = "interrupted"
            result = {}
        elif method == "thread/items/list":
            assert state["status"] == "interrupted" and params["turnId"] == "current-turn"
            item_id = "late-command" if params.get("cursor") else "current-command"
            result = {"data": [{"turnId": "current-turn", "item": {
                "type": "commandExecution", "id": item_id, "status": "completed"}}],
                "nextCursor": None if params.get("cursor") else "second-items"}
        elif method == "thread/backgroundTerminals/list":
            result = {"data": list(state["terminals"])}
        elif method == "thread/backgroundTerminals/terminate":
            state["terminals"] = [row for row in state["terminals"] if row["processId"] != params["processId"]]
            result = {"terminated": True}
        else:
            pytest.fail(method)
        session.messages.put({"id": packet["id"], "result": result})

    monkeypatch.setattr(session, "_write", write)
    return session, state


_STREAM_DISCONNECT_INFO = {"responseStreamDisconnected": {"httpStatusCode": None}}


@pytest.mark.parametrize(("info", "fault"), [
    (_STREAM_DISCONNECT_INFO, None),
    ("serverOverloaded", None),
    (_STREAM_DISCONNECT_INFO, "native-error-before-terminal"),
    ("serverOverloaded", "native-error-before-terminal"),
    (_STREAM_DISCONNECT_INFO, "other"),
    (_STREAM_DISCONNECT_INFO, "cyberPolicy"),
    (_STREAM_DISCONNECT_INFO, "unauthorized"),
    (_STREAM_DISCONNECT_INFO, "usageLimitExceeded"),
    (_STREAM_DISCONNECT_INFO, "rateLimitExceeded"),
    (_STREAM_DISCONNECT_INFO, "http401"),
    (_STREAM_DISCONNECT_INFO, "http429"),
    (_STREAM_DISCONNECT_INFO, "bad-status"),
    ("serverOverloaded", "commandExecution"),
    (_STREAM_DISCONNECT_INFO, "fileChange"),
    ("serverOverloaded", "dynamicToolCall"),
    (_STREAM_DISCONNECT_INFO, "mcpToolCall"),
    ("serverOverloaded", "webSearch"),
    (_STREAM_DISCONNECT_INFO, "collabAgentToolCall"),
    ("serverOverloaded", "futureItem"),
    (_STREAM_DISCONNECT_INFO, "delivery"),
    ("serverOverloaded", "correction"),
    (_STREAM_DISCONNECT_INFO, "wrong-turn"),
    ("serverOverloaded", "missing-data"),
    (_STREAM_DISCONNECT_INFO, "cursor-cycle"),
    ("serverOverloaded", "new-turn"),
    (_STREAM_DISCONNECT_INFO, "late-tool"),
    ("serverOverloaded", "changed-error"),
    (_STREAM_DISCONNECT_INFO, "pending-terminal"),
    ("serverOverloaded", "interrupted"),
    (_STREAM_DISCONNECT_INFO, "completed"),
    ("serverOverloaded", "terminal-deadline"),
    (_STREAM_DISCONNECT_INFO, "inventory-deadline"),
    ("serverOverloaded", "recheck-deadline"),
])
def test_transient_recovery_requires_complete_native_terminal_and_effect_readback(tmp_path, monkeypatch, fault, info):
    session = chat_agent.CodexChatAgentSession(process=SimpleNamespace(poll=lambda: None),
        messages=queue.Queue(), thread_id="recovery-thread", work_dir=tmp_path,
        response_timeout_sec=.2)
    clock = _native_control_clock(monkeypatch)
    calls = []
    reads = 0

    def write(packet):
        nonlocal reads
        method, params = packet["method"], packet["params"]
        calls.append((method, params))
        assert params["threadId"] == "recovery-thread"
        if method == "thread/turns/list":
            reads += 1
            observed_info = info
            if fault in {"other", "cyberPolicy", "unauthorized", "usageLimitExceeded", "rateLimitExceeded"}:
                observed_info = fault
            if fault in {"http401", "http429", "bad-status"}:
                observed_info = {"responseStreamDisconnected": {"httpStatusCode": {
                    "http401": 401, "http429": 429, "bad-status": True,
                }[fault]}}
            if fault == "changed-error" and reads > 1:
                observed_info = "other"
            result = {"data": [{"id": "failed-turn", "status": "failed", "error": {
                "codexErrorInfo": observed_info, "message": "private fixture detail",
            }}]}
            if fault == "new-turn":
                result["data"].insert(0, {"id": "new-turn", "status": "inProgress"})
            if fault == "pending-terminal" or (fault == "native-error-before-terminal" and reads == 1):
                result["data"][0].update(status="interrupted", error=None, completedAt=None)
            if fault in {"interrupted", "completed"}:
                result["data"][0].update(status=fault, error=None, completedAt=1)
        else:
            assert method == "thread/items/list"
            item = {"id": "request", "type": "userMessage"}
            if params.get("cursor"):
                item = {"id": "answer", "type": "agentMessage", "delivery": None}
                if fault == "late-tool":
                    item["type"] = "commandExecution"
                if fault == "correction":
                    item["type"] = "userMessage"
            elif fault in {"commandExecution", "fileChange", "dynamicToolCall", "mcpToolCall",
                           "webSearch", "collabAgentToolCall", "futureItem"}:
                item["type"] = fault
            if fault == "delivery":
                item.update(type="agentMessage", delivery={"status": "delivered"})
            result = {"data": [{"turnId": "wrong" if fault == "wrong-turn" else "failed-turn", "item": item}],
                "nextCursor": "second" if not params.get("cursor") or fault == "cursor-cycle" else None}
            if fault == "missing-data":
                result.pop("data")
        if ((fault == "terminal-deadline" and method == "thread/turns/list" and reads == 1)
                or (fault == "inventory-deadline" and method == "thread/items/list")
                or (fault == "recheck-deadline" and method == "thread/turns/list" and reads == 2)):
            clock.now = session.response_timeout_sec
        session.messages.put({"id": packet["id"], "result": result})

    monkeypatch.setattr(session, "_write", write)
    proof = session.transport_retry_readback("failed-turn")
    if fault in {None, "native-error-before-terminal"}:
        assert proof == {"thread_id": "recovery-thread", "turn_id": "failed-turn", "item_count": 2,
                         "codex_error_info": info}
        assert reads == (3 if fault else 2) and len(calls) == reads + 2
        assert "private fixture" not in json.dumps(proof)
    else:
        assert proof is None
    if fault in {"terminal-deadline", "inventory-deadline", "recheck-deadline"}:
        assert clock.now == session.response_timeout_sec
    assert all(method in {"thread/turns/list", "thread/items/list"} for method, _ in calls)


@pytest.mark.parametrize("fault", [None, "older", "tool", "answer", "foreign", "late-message", "policy"])
def test_routing_timeout_recovery_requires_latest_user_only_stable_native_inventory(tmp_path, monkeypatch, fault):
    session = chat_agent.CodexChatAgentSession(process=SimpleNamespace(poll=lambda: None),
        messages=queue.Queue(), thread_id="routing-thread", work_dir=tmp_path)
    reads = 0

    def write(packet):
        nonlocal reads
        method, params = packet["method"], packet["params"]
        assert params["threadId"] == "routing-thread"
        if method == "thread/turns/list":
            reads += 1
            error = {"codexErrorInfo": "cyberPolicy" if fault == "policy" else "other",
                "message": "changed private detail" if fault == "late-message" and reads > 1
                           else "workspace routing discovery timed out"}
            rows = [{"id": "failed", "status": "failed", "error": error}]
            if fault == "older":
                rows.insert(0, {"id": "newer-completed", "status": "completed"})
            result = {"data": rows}
        else:
            assert method == "thread/items/list" and params["turnId"] == "failed"
            rows = [{"turnId": "foreign" if fault == "foreign" else "failed",
                "item": {"id": "request", "type": "userMessage"}}]
            if params.get("cursor"):
                rows = [{"turnId": "failed", "item": {"id": "later",
                    "type": "commandExecution" if fault == "tool" else "agentMessage"}}]
            result = {"data": rows, "nextCursor": "next" if fault in {"tool", "answer"}
                      and not params.get("cursor") else None}
        session.messages.put({"id": packet["id"], "result": result})

    monkeypatch.setattr(session, "_write", write)
    proof = session.transport_retry_readback("failed")
    if fault is None:
        assert proof == {"thread_id": "routing-thread", "turn_id": "failed", "item_count": 1,
            "codex_error_info": "other", "pre_execution_routing_timeout": True}
        assert reads == 2
    else:
        assert proof is None


@pytest.mark.parametrize("fault", [None, "missing-item", "interrupted", "failed", "foreign-turn", "unknown-item", "tool", "ack-only"])
def test_history_compaction_requires_its_native_item_and_terminal_turn(tmp_path, monkeypatch, fault):
    session = chat_agent.CodexChatAgentSession(process=SimpleNamespace(poll=lambda: None),
        messages=queue.Queue(), thread_id="history-thread", work_dir=tmp_path, response_timeout_sec=.02, idle_timeout_sec=.02)
    calls = []
    def write(packet):
        calls.append(packet["method"])
        assert packet["method"] == "thread/compact/start" and packet["params"] == {"threadId": "history-thread"}
        session.messages.put({"id": packet["id"], "result": {}})
        if fault == "ack-only":
            return
        rows = [
            {"method": "turn/started", "params": {"threadId": "history-thread", "turn": {"id": "compact-turn"}}},
            {"method": "item/started", "params": {"threadId": "history-thread", "turnId": "compact-turn",
                "item": {"id": "compact-item", "type": "contextCompaction"}}},
            {"method": "item/completed", "params": {"threadId": "history-thread", "turnId": "compact-turn",
                "item": {"id": "compact-item", "type": "contextCompaction"}}},
            {"method": "turn/completed", "params": {"threadId": "history-thread", "turn": {
                "id": "compact-turn", "status": "interrupted" if fault == "interrupted" else "failed" if fault == "failed" else "completed",
                "error": {"codexErrorInfo": "contextWindowExceeded"} if fault == "failed" else None}}},
        ]
        if fault == "missing-item":
            rows.pop(2)
        if fault == "foreign-turn":
            rows[2]["params"]["turnId"] = "another-turn"
        if fault in {"unknown-item", "tool"}:
            rows[1]["params"]["item"]["type"] = "futureEffect" if fault == "unknown-item" else "commandExecution"
        for event in rows:
            session.messages.put(event)
    monkeypatch.setattr(session, "_write", write)
    if fault is None:
        session.compact_history()
    else:
        with pytest.raises(chat_agent.CodexChatAgentError):
            session.compact_history()
    assert calls == ["thread/compact/start"]


@pytest.mark.parametrize("observation,expected", [
    ("current", 280000), ("missing", None), ("billable", None), ("invalid", None), ("small-window", 0),
])
def test_history_compaction_only_uses_the_recomputed_context_size(tmp_path, monkeypatch, observation, expected):
    session = chat_agent.CodexChatAgentSession(process=SimpleNamespace(poll=lambda: None),
        messages=queue.Queue(), thread_id="history-thread", work_dir=tmp_path, response_timeout_sec=1)
    thread, turn = "history-thread", "compact-turn"
    item = {"id": "compact-item", "type": "contextCompaction"}

    def emit(method, **params):
        session.messages.put({"method": method, "params": {"threadId": thread, **params}})

    def usage(total, *, input_tokens=0, window=475000):
        emit("thread/tokenUsage/updated", turnId=turn, tokenUsage={"modelContextWindow": window, "last": {
            "totalTokens": total, "inputTokens": input_tokens, "outputTokens": 0,
            "cachedInputTokens": 0, "reasoningOutputTokens": 0,
        }})

    def write(packet):
        session.messages.put({"id": packet["id"], "result": {}})
        emit("turn/started", turn={"id": turn})
        usage(1)  # An earlier thread snapshot can precede the compaction item.
        emit("item/started", turnId=turn, item=item)
        if observation != "missing":
            usage(101, input_tokens=100)
        if observation == "current":
            usage(100000)
        elif observation == "invalid":
            usage(100000, window=True)
        elif observation == "small-window":
            usage(399999, window=400000)
        emit("item/completed", turnId=turn, item=item)
        emit("turn/completed", turn={"id": turn, "status": "completed"})

    monkeypatch.setattr(session, "_write", write)
    assert session.compact_history() == expected


@pytest.mark.parametrize("fault", [None, "older", "host-other", "active", "tool", "answer", "correction",
    "foreign", "unknown", "changed-error", "policy", "usage", "unauthorized", "http401"])
def test_historical_context_recovery_reads_only_proven_pre_execution_failure(tmp_path, monkeypatch, fault):
    session = chat_agent.CodexChatAgentSession(process=SimpleNamespace(poll=lambda: None),
        messages=queue.Queue(), thread_id="original-thread", work_dir=tmp_path, response_timeout_sec=.2)
    calls, reads = [], 0

    def write(packet):
        nonlocal reads
        method, params = packet["method"], packet["params"]
        calls.append(method)
        assert params["threadId"] == "original-thread"
        if method == "thread/turns/list":
            reads += 1
            info = {"host-other": "other", "policy": "cyberPolicy", "usage": "usageLimitExceeded",
                "unauthorized": "unauthorized", "http401": {"responseStreamDisconnected": {"httpStatusCode": 401}}}.get(fault, "contextWindowExceeded")
            if fault == "changed-error" and reads > 1:
                info = "other"
            rows = [{"id": "failed", "status": "failed", "error": {"codexErrorInfo": info}}]
            if fault in {"older", "active"}:
                rows.insert(0, {"id": "later", "status": "completed" if fault == "older" else "inProgress"})
            result = {"data": rows}
        else:
            assert method == "thread/items/list" and params["turnId"] == "failed"
            kind = {"tool": "commandExecution", "answer": "agentMessage", "unknown": "futureItem"}.get(fault, "userMessage")
            rows = [{"turnId": "foreign" if fault == "foreign" else "failed", "item": {"id": "input", "type": kind}}]
            if fault == "correction":
                rows.append({"turnId": "failed", "item": {"id": "correction", "type": "userMessage"}})
            result = {"data": rows}
        session.messages.put({"id": packet["id"], "result": result})

    monkeypatch.setattr(session, "_write", write)
    proof = failed_request_readback(session, "failed")
    if fault in {None, "older", "host-other", "usage"}:
        assert proof == {"thread_id": "original-thread", "turn_id": "failed",
            "only_original_user_item": True, "codex_error_info": "usageLimitExceeded" if fault == "usage" else
            "other" if fault == "host-other" else "contextWindowExceeded"}
    else:
        assert proof is None
    assert set(calls) <= {"thread/turns/list", "thread/items/list"}


@pytest.mark.parametrize("case", [
    "valid", "answer", "completed", "active", "policy", "duplicate_user",
    "empty_items", "missing_item_id", "foreign_item", "only_compaction",
    "malformed_turns", "unstable_turns", "empty", "pruned", "rpc-error",
])
def test_failed_request_readback_distinguishes_contradiction_from_unavailable_history(tmp_path, monkeypatch, case):
    session = chat_agent.CodexChatAgentSession(process=SimpleNamespace(poll=lambda: None),
        messages=queue.Queue(), thread_id="original-thread", work_dir=tmp_path, response_timeout_sec=.2)
    turns_reads = 0

    def write(packet):
        nonlocal turns_reads
        method = packet["method"]
        if case == "rpc-error":
            session.messages.put({"id": packet["id"], "error": {"code": -32000, "message": "history unavailable"}})
            return
        if method == "thread/turns/list":
            turns_reads += 1
            if case == "empty":
                rows = []
            elif case == "pruned":
                rows = [{"id": "other-turn", "status": "completed"}]
            elif case == "malformed_turns":
                rows = [
                    {"id": "failed", "status": "failed", "error": {"codexErrorInfo": "other"}},
                    {"id": "failed", "status": "failed", "error": {"codexErrorInfo": "other"}},
                ]
            elif case in {"only_compaction", "unstable_turns"}:
                rows = [{"id": "failed", "status": "failed", "error": {
                    "codexErrorInfo": "other", "message": "workspace routing discovery timed out",
                }}]
                if case == "unstable_turns" and turns_reads % 2 == 0:
                    rows.insert(0, {"id": "later-routing", "status": "failed", "error": {
                        "codexErrorInfo": "other", "message": "workspace routing discovery timed out",
                    }})
            else:
                status = "completed" if case == "completed" else "failed"
                info = "cyberPolicy" if case == "policy" else "other"
                rows = [{"id": "failed", "status": status, "error": {"codexErrorInfo": info}}]
                if case == "active":
                    rows.insert(0, {"id": "later", "status": "inProgress"})
            result = {"data": rows}
        else:
            if case == "empty_items":
                rows = []
            elif case == "missing_item_id":
                rows = [{"turnId": "failed", "item": {"type": "userMessage"}}]
            elif case == "foreign_item":
                rows = [{"turnId": "other-turn", "item": {"id": "input", "type": "userMessage"}}]
            elif case == "only_compaction":
                rows = [{"turnId": "failed", "item": {"id": "compact-1", "type": "contextCompaction"}}]
            else:
                rows = [{"turnId": "failed", "item": {"id": "input", "type": "userMessage"}}]
                if case == "answer":
                    rows.append({"turnId": "failed", "item": {"id": "reply", "type": "agentMessage"}})
                elif case == "duplicate_user":
                    rows.append({"turnId": "failed", "item": {"id": "input-2", "type": "userMessage"}})
            result = {"data": rows}
        session.messages.put({"id": packet["id"], "result": result})

    monkeypatch.setattr(session, "_write", write)
    default_proof = failed_request_readback(session, "failed")
    marked_proof = failed_request_readback(session, "failed", include_contradiction=True)
    detailed_proof = failed_request_readback(
        session, "failed", include_contradiction=True, contradiction_detail=True,
    )
    if case == "valid":
        expected = {"thread_id": "original-thread", "turn_id": "failed",
            "only_original_user_item": True, "codex_error_info": "other"}
        assert default_proof == expected and marked_proof == expected and detailed_proof == expected
    elif case in {"answer", "completed", "policy", "duplicate_user"}:
        assert default_proof is None
        assert marked_proof == {"contradicted": True}
        assert detailed_proof == {
            "contradicted": True,
            "explicit_contradiction": True,
            "thread_id": "original-thread",
            "turn_id": "failed",
        }
    elif case == "active":
        assert default_proof is None
        assert marked_proof == {"contradicted": True}
        assert detailed_proof == {
            "contradicted": True,
            "in_progress": True,
            "thread_id": "original-thread",
            "turn_id": "failed",
        }
    elif case in {"empty_items", "only_compaction", "empty", "pruned", "rpc-error"}:
        assert default_proof is None
        assert marked_proof is None
        assert detailed_proof is None
    else:
        assert default_proof is None
        assert detailed_proof is None


@pytest.mark.parametrize("older_state", ["valid", "explicit_contradiction", "empty"])
def test_failed_request_observation_prioritizes_definitive_over_in_progress(tmp_path, monkeypatch, older_state):
    import loopx.capabilities.native_chat.codex_adapter as codex_adapter

    script = tmp_path / "fake_codex.py"
    queried_threads = tmp_path / "queried.jsonl"
    script.write_text(f"""import json, sys
from pathlib import Path
log = Path({str(queried_threads)!r})
for raw in sys.stdin:
    req = json.loads(raw)
    method = req.get("method")
    if method == "initialize":
        print(json.dumps({{"id": req["id"], "result": {{}}}}), flush=True)
    elif method == "thread/turns/list":
        tid = req["params"]["threadId"]
        with log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({{"method": method, "threadId": tid}}) + "\\n")
        if tid == "newer-thread":
            rows = [{{"id": "unrelated-active", "status": "inProgress"}}]
        elif {older_state!r} == "empty":
            rows = []
        else:
            rows = [{{"id": "target-turn", "status": "failed", "error": {{"codexErrorInfo": "other"}}}}]
        print(json.dumps({{"id": req["id"], "result": {{"data": rows}}}}), flush=True)
    elif method == "thread/items/list":
        tid = req["params"]["threadId"]
        items = [{{"turnId": "target-turn", "item": {{"id": "u1", "type": "userMessage"}}}}]
        if tid == "older-thread" and {older_state!r} == "explicit_contradiction":
            items.append({{"turnId": "target-turn", "item": {{"id": "a1", "type": "agentMessage"}}}})
        print(json.dumps({{"id": req["id"], "result": {{"data": items}}}}), flush=True)
""", encoding="utf-8")
    real_popen = codex_adapter.subprocess.Popen

    def launch(command, *args, **kwargs):
        if command and command[0] == "fake-codex":
            command = [sys.executable, str(script)]
        return real_popen(command, *args, **kwargs)

    monkeypatch.setattr(codex_adapter.subprocess, "Popen", launch)
    result = codex_adapter.CodexAppServerAdapter.failed_request_observation(
        codex_bin="fake-codex", codex_home=tmp_path,
        thread_ids=["newer-thread", "older-thread"], turn_id="target-turn",
        include_contradiction=True, contradiction_detail=True)
    observed = [json.loads(line)["threadId"] for line in queried_threads.read_text(encoding="utf-8").splitlines()]
    if older_state == "valid":
        assert result == {"thread_id": "older-thread", "turn_id": "target-turn",
            "only_original_user_item": True, "codex_error_info": "other"}
        assert observed == ["newer-thread", "older-thread", "older-thread"]
    elif older_state == "explicit_contradiction":
        assert result == {"contradicted": True, "explicit_contradiction": True,
            "thread_id": "older-thread", "turn_id": "target-turn"}
        assert observed == ["newer-thread", "older-thread"]
    else:
        assert result == {"contradicted": True, "in_progress": True,
            "thread_id": "newer-thread", "turn_id": "target-turn"}
        assert observed == ["newer-thread", "older-thread"]


@pytest.mark.parametrize("newer_state", ["contradicted", "empty"])
def test_failed_request_observation_stops_immediately_on_contradiction(tmp_path, monkeypatch, newer_state):
    import loopx.capabilities.native_chat.codex_adapter as codex_adapter

    script = tmp_path / "fake_codex.py"
    queried_threads = tmp_path / "queried.jsonl"
    script.write_text(f"""import json, sys
from pathlib import Path
log = Path({str(queried_threads)!r})
for raw in sys.stdin:
    req = json.loads(raw)
    method = req.get("method")
    if method == "initialize":
        print(json.dumps({{"id": req["id"], "result": {{}}}}), flush=True)
    elif method == "thread/turns/list":
        tid = req["params"]["threadId"]
        with log.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({{"method": method, "threadId": tid}}) + "\\n")
        if tid == "newer-thread":
            rows = [] if {newer_state!r} == "empty" else [{{"id": "target-turn", "status": "failed", "error": {{"codexErrorInfo": "other"}}}}]
        else:
            rows = [{{"id": "target-turn", "status": "failed", "error": {{"codexErrorInfo": "other"}}}}]
        print(json.dumps({{"id": req["id"], "result": {{"data": rows}}}}), flush=True)
    elif method == "thread/items/list":
        tid = req["params"]["threadId"]
        items = [{{"turnId": "target-turn", "item": {{"id": "u1", "type": "userMessage"}}}}]
        if tid == "newer-thread":
            items.append({{"turnId": "target-turn", "item": {{"id": "a1", "type": "agentMessage"}}}})
        print(json.dumps({{"id": req["id"], "result": {{"data": items}}}}), flush=True)
""", encoding="utf-8")
    real_popen = codex_adapter.subprocess.Popen

    def launch(command, *args, **kwargs):
        if command and command[0] == "fake-codex":
            command = [sys.executable, str(script)]
        return real_popen(command, *args, **kwargs)

    monkeypatch.setattr(codex_adapter.subprocess, "Popen", launch)
    result = codex_adapter.CodexAppServerAdapter.failed_request_observation(
        codex_bin="fake-codex", codex_home=tmp_path,
        thread_ids=["newer-thread", "older-thread"], turn_id="target-turn",
        include_contradiction=True)
    observed = [json.loads(line)["threadId"] for line in queried_threads.read_text(encoding="utf-8").splitlines()]
    if newer_state == "contradicted":
        assert result == {"contradicted": True, "thread_id": "newer-thread", "turn_id": "target-turn"}
        assert observed == ["newer-thread"]
    else:
        assert result == {"thread_id": "older-thread", "turn_id": "target-turn",
            "only_original_user_item": True, "codex_error_info": "other"}
        assert observed == ["newer-thread", "older-thread", "older-thread"]


@pytest.mark.parametrize("fault", [None, "older", "active", "tool", "answer", "reasoning", "compaction",
    "unknown", "correction", "foreign", "duplicate", "changed-items", "changed-turn", "native-error"])
def test_disconnected_latest_interruption_requires_stable_user_only_inventory(tmp_path, monkeypatch, fault):
    session = chat_agent.CodexChatAgentSession(process=SimpleNamespace(poll=lambda: None),
        messages=queue.Queue(), thread_id="original", work_dir=tmp_path, response_timeout_sec=.2)
    calls, counts = [], {"thread/turns/list": 0, "thread/items/list": 0}

    def write(packet):
        method, params = packet["method"], packet["params"]
        calls.append(method)
        assert params["threadId"] == "original"
        if method == "thread/turns/list":
            counts[method] += 1
            rows = [{"id": "interrupted", "status": "interrupted"}]
            if fault == "native-error":
                rows[0]["error"] = {"codexErrorInfo": "cyberPolicy"}
            if fault in {"older", "active"} or fault == "changed-turn" and counts[method] > 1:
                rows.insert(0, {"id": "later", "status": "inProgress" if fault == "active" else "completed"})
        elif method == "thread/items/list":
            counts[method] += 1
            rows = [{"turnId": "foreign" if fault == "foreign" else "interrupted",
                "item": {"id": "user", "type": "userMessage"}}]
            kind = {"tool": "commandExecution", "answer": "agentMessage", "unknown": "futureItem",
                "correction": "userMessage", "duplicate": "userMessage", "reasoning": "reasoning",
                "compaction": "contextCompaction"}.get(fault)
            if fault == "changed-items" and counts[method] > 1:
                kind = "commandExecution"
            if kind:
                rows.append({"turnId": "interrupted", "item": {
                    "id": "user" if fault == "duplicate" else "extra", "type": kind}})
        else:
            pytest.fail("The original user-only inventory must not require an unsupported or unrelated native RPC")
        session.messages.put({"id": packet["id"], "result": {"data": rows}})

    monkeypatch.setattr(session, "_write", write)
    proof = failed_request_readback(session, "interrupted")
    assert proof == ({"thread_id": "original", "turn_id": "interrupted", "only_original_user_item": True,
        "interrupted_before_execution": True} if fault is None else None)
    assert set(calls) <= {"thread/turns/list", "thread/items/list"}
    if fault is None:
        assert counts == {"thread/turns/list": 2, "thread/items/list": 2}


@pytest.mark.parametrize(("compact", "reverse", "diagnostic", "fault"), [
    (False, False, "timed out", None),
    (False, True, "failed", None),
    (True, False, "failed", None),
    (True, True, "timed out", None),
    (True, False, "failed", "tool"),
    (False, True, "timed out", "answer"),
    (True, True, "timed out", "unknown"),
    (False, False, "failed", "correction"),
    (False, False, "timed out", "older"),
    (True, True, "timed out", "older"),
    (True, False, "timed out", "changed"),
    (True, True, "failed", "duplicate"),
])
def test_routing_failure_readback_allows_only_native_compaction_before_execution(tmp_path, monkeypatch, compact, reverse, diagnostic, fault):
    session = chat_agent.CodexChatAgentSession(process=SimpleNamespace(poll=lambda: None),
        messages=queue.Queue(), thread_id="routing-thread", work_dir=tmp_path, response_timeout_sec=.2)
    reads = 0

    def write(packet):
        nonlocal reads
        if packet["method"] == "thread/turns/list":
            reads += 1
            message = ("Error running remote compact task: " if compact else "") + f"workspace routing discovery {diagnostic}"
            if fault == "changed" and reads > 1:
                message = "different private error"
            rows = [{"id": "failed", "status": "failed", "error": {"codexErrorInfo": "other", "message": message}}]
            if fault == "older":
                rows.insert(0, {"id": "newer", "status": "completed"})
            result = {"data": rows}
        else:
            items = [{"turnId": "failed", "item": {"id": "user", "type": "userMessage"}}]
            if compact:
                items.append({"turnId": "failed", "item": {"id": "compact", "type": "contextCompaction"}})
            kind = {"tool": "commandExecution", "answer": "agentMessage", "unknown": "futureItem",
                "correction": "userMessage", "duplicate": "contextCompaction"}.get(fault)
            if kind:
                items.append({"turnId": "failed", "item": {"id": "user" if fault == "duplicate" else "extra", "type": kind}})
            if reverse:
                items.reverse()
            # Exercise the complete paginated inventory, including late tools.
            cursor = packet["params"].get("cursor")
            result = {"data": items[1:] if cursor else items[:1],
                "nextCursor": "next" if len(items) > 1 and not cursor else None}
        session.messages.put({"id": packet["id"], "result": result})

    monkeypatch.setattr(session, "_write", write)
    proof = failed_request_readback(session, "failed")
    if fault is None or (fault == "older" and not compact):
        assert proof == {"thread_id": "routing-thread", "turn_id": "failed",
            "only_original_user_item": not compact, "only_pre_execution_items": True,
            "codex_error_info": "other", "pre_execution_routing_timeout": True}
        error = chat_agent._terminal_turn_error({"codexErrorInfo": "other", "message":
            ("Error running remote compact task: " if compact else "") + f"workspace routing discovery {diagnostic}"}, "fallback")
        assert error.error_code == "upstream_transport_failure" and error.native_routing_timeout
    else:
        assert proof is None


@pytest.mark.parametrize("compact", [False, True])
@pytest.mark.parametrize("fault", [None, "external-url", "status-403", "disconnect-variant", "tool", "answer", "older-compaction"])
def test_loopback_relay_auth_readback_is_strictly_bounded(tmp_path, monkeypatch, compact, fault):
    session = chat_agent.CodexChatAgentSession(process=SimpleNamespace(poll=lambda: None),
        messages=queue.Queue(), thread_id="relay-thread", work_dir=tmp_path, response_timeout_sec=.2)
    url = "https://api.openai.com/v1/responses" if fault == "external-url" else "http://127.0.0.1:57500/v1/responses"
    status = 403 if fault == "status-403" else 401
    variant = "responseStreamDisconnected" if fault == "disconnect-variant" else "httpConnectionFailed"
    prefix = "Error running remote compact task: " if compact else ""
    message = f"{prefix}unexpected status {status}: OpenAI API fallback request could not complete., url: {url}"

    def write(packet):
        method = packet["method"]
        if method == "thread/turns/list":
            rows = [{"id": "failed", "status": "failed", "error": {
                "codexErrorInfo": {variant: {"httpStatusCode": status}}, "message": message}}]
            if fault == "older-compaction":
                rows.insert(0, {"id": "newer", "status": "completed"})
            result = {"data": rows}
        else:
            items = [{"turnId": "failed", "item": {"id": "user", "type": "userMessage"}}]
            if compact:
                items.append({"turnId": "failed", "item": {"id": "compact", "type": "contextCompaction"}})
            if fault in {"tool", "answer"}:
                items.append({"turnId": "failed", "item": {"id": "extra",
                    "type": "commandExecution" if fault == "tool" else "agentMessage"}})
            result = {"data": items}
        session.messages.put({"id": packet["id"], "result": result})

    monkeypatch.setattr(session, "_write", write)
    proof = failed_request_readback(session, "failed")
    if fault is None or (fault == "older-compaction" and not compact):
        assert proof == {"thread_id": "relay-thread", "turn_id": "failed",
            "only_original_user_item": not compact, "only_pre_execution_items": True,
            "codex_error_info": {variant: {"httpStatusCode": 401}}, "loopback_relay_auth_failure": True}
    else:
        assert proof is None


@pytest.mark.parametrize("message", [None, {}, [], "workspace routing discovery timed out: extra",
    "workspace routing discovery failed: extra", "Please retry: workspace routing discovery failed", "unknown"])
def test_routing_diagnostic_is_an_exact_provider_diagnostic(message):
    error = {"codexErrorInfo": "other", "message": message}
    assert not chat_agent._routing_discovery_timeout(error)
    assert chat_agent._terminal_turn_error(error, "fallback").error_code == "host_gate"


def test_stop_cancels_completed_and_late_command_items_but_preserves_older_terminal(tmp_path, monkeypatch):
    session, state = _stop_server(tmp_path, monkeypatch)
    session.interrupt("current-turn")
    assert state["terminals"] == [{"itemId": "old-command", "processId": "old-pty"}]
    before_retry = len(state["calls"])
    session.interrupt("current-turn")
    assert all(method not in {"turn/interrupt", "thread/backgroundTerminals/terminate"}
               for method, _ in state["calls"][before_retry:])


@pytest.mark.parametrize("failure", ["turn/interrupt", "thread/items/list",
                                    "thread/backgroundTerminals/list", "thread/backgroundTerminals/terminate"])
def test_stop_rejected_control_rpc_does_not_claim_success(tmp_path, monkeypatch, failure):
    session, state = _stop_server(tmp_path, monkeypatch, failure=failure)
    with pytest.raises(chat_agent.CodexChatAgentError, match="rejected"):
        session.interrupt("current-turn")
    assert {row["processId"] for row in state["terminals"]} == {"old-pty", "current-pty", "late-pty"}


@pytest.mark.parametrize("fault", ["wrong-turn", "cursor-cycle", "missing-data", "false-receipt"])
def test_stop_requires_complete_scoped_inventory_and_terminal_readback(tmp_path, monkeypatch, fault):
    session, state = _stop_server(tmp_path, monkeypatch)
    original = session._write

    def write(packet):
        method = packet["method"]
        if method == "thread/items/list" and fault in {"wrong-turn", "cursor-cycle", "missing-data"}:
            result = {} if fault == "missing-data" else {"data": [{
                "turnId": "old-turn" if fault == "wrong-turn" else "current-turn",
                "item": {"type": "commandExecution", "id": "current-command"}}],
                "nextCursor": "repeat" if fault == "cursor-cycle" else None}
            session.messages.put({"id": packet["id"], "result": result})
        elif method == "thread/backgroundTerminals/terminate" and fault == "false-receipt":
            session.messages.put({"id": packet["id"], "result": {"terminated": False}})
        else:
            original(packet)

    monkeypatch.setattr(session, "_write", write)
    with pytest.raises(chat_agent.CodexChatAgentError):
        session.interrupt("current-turn")
    assert len(state["terminals"]) == 3


def test_stop_waits_for_native_turn_terminal_before_command_inventory(tmp_path, monkeypatch):
    session, state = _stop_server(tmp_path, monkeypatch)
    original = session._write
    reads = 0

    def write(packet):
        nonlocal reads
        if packet["method"] == "thread/turns/list":
            reads += 1
            state["status"] = "interrupted" if reads >= 3 else "inProgress"
        original(packet)
        if packet["method"] == "turn/interrupt":
            state["status"] = "inProgress"

    monkeypatch.setattr(session, "_write", write)
    session.interrupt("current-turn")
    assert reads == 3 and len(state["terminals"]) == 1


@pytest.mark.parametrize("conflict", ["current-command", "unrelated-command"])
def test_stop_accounts_for_wire_events_arriving_during_terminal_listing(tmp_path, monkeypatch, conflict):
    session, state = _stop_server(tmp_path, monkeypatch)
    original = session._write

    def write(packet):
        if packet["method"] == "thread/backgroundTerminals/list":
            for turn in ("earlier", "later"):
                session.messages.put({"method": "item/started", "params": {
                    "threadId": session.thread_id, "turnId": turn,
                    "item": {"type": "commandExecution", "id": conflict}}})
        original(packet)

    monkeypatch.setattr(session, "_write", write)
    if conflict == "current-command":
        with pytest.raises(chat_agent.CodexChatAgentError, match="conflicting command ownership"):
            session.interrupt("current-turn")
        assert not any(method.endswith("/terminate") for method, _ in state["calls"])
    else:
        session.interrupt("current-turn")
        assert [t["itemId"] for t in state["terminals"]] == ["old-command"]


def test_stop_uses_scoped_wire_items_when_native_history_omits_aborted_commands(tmp_path, monkeypatch):
    session, state = _stop_server(tmp_path, monkeypatch)
    original = session._write
    # The same item ID on another thread or Turn cannot authorize cancellation.
    for thread, turn, item in [("foreign", "current-turn", "old-command"),
                               ("stop-thread", "old-turn", "old-command"),
                               ("stop-thread", "current-turn", "current-command")]:
        session.messages.put({"method": "item/completed", "params": {
            "threadId": thread, "turnId": turn,
            "item": {"type": "commandExecution", "id": item, "status": "completed"}}})

    def write(packet):
        if packet["method"] == "turn/interrupt":
            session.messages.put({"method": "item/commandExecution/outputDelta", "params": {
                "threadId": "stop-thread", "turnId": "current-turn", "itemId": "late-command", "delta": "tick"}})
        if packet["method"] == "thread/items/list":
            session.messages.put({"id": packet["id"], "result": {"data": []}})
        else:
            original(packet)

    monkeypatch.setattr(session, "_write", write)
    session.interrupt("current-turn")
    assert state["terminals"] == [{"itemId": "old-command", "processId": "old-pty"}]


def test_control_deadline_still_expires_when_event_dispatch_is_contended(tmp_path, monkeypatch):
    session = chat_agent.CodexChatAgentSession(process=SimpleNamespace(poll=lambda: None),
        messages=queue.Queue(), thread_id="stop-thread", work_dir=tmp_path,
        response_timeout_sec=.3)
    monkeypatch.setattr(session, "_write", lambda _: None)
    session._message_dispatch_lock.acquire()
    try:
        started = time.monotonic()
        with pytest.raises(chat_agent.CodexChatAgentError):
            session.interrupt("current-turn")
        assert time.monotonic() - started < .8
        assert not session._response_waiters
    finally:
        session._message_dispatch_lock.release()


def _system_toolchain_fixture(monkeypatch, *, selected="/Library/Developer/CommandLineTools",
                              uid=0, writable=False, symlink=False, mutable_parent=False,
                              unsafe_path=None, unsafe_kind="mode"):
    root = Path(selected)
    binary = root / "usr/bin/git"
    checked_paths = {binary, *binary.parents}
    unsafe_path = Path(unsafe_path) if unsafe_path else None
    real_stat, real_resolve = Path.stat, Path.resolve
    real_run, real_access = chat_agent.subprocess.run, chat_agent.os.access
    probes = []

    def run(command, **kwargs):
        if command != ["/usr/bin/xcode-select", "--print-path"]:
            return real_run(command, **kwargs)
        probes.append((command, kwargs))
        return SimpleNamespace(returncode=0, stdout=selected + "\n")

    def metadata(path, *args, **kwargs):
        if path in checked_paths:
            mode = (stat.S_IFREG if path == binary else stat.S_IFDIR) | 0o755
            unsafe = writable or (mutable_parent and path == binary.parent) or (
                path == unsafe_path and unsafe_kind == "mode")
            owner = 501 if path == unsafe_path and unsafe_kind == "owner" else uid
            return SimpleNamespace(st_uid=owner, st_mode=mode | (0o020 if unsafe else 0))
        return real_stat(path, *args, **kwargs)

    def resolve(path, *args, **kwargs):
        if path in checked_paths:
            return Path("/private/toolchain") if symlink or (
                path == unsafe_path and unsafe_kind == "symlink") else path
        return real_resolve(path, *args, **kwargs)

    def access(path, mode):
        if path in checked_paths:
            if mode == chat_agent.os.W_OK:
                return path == unsafe_path and unsafe_kind == "acl"
            return path == binary and mode == chat_agent.os.X_OK
        return real_access(path, mode)

    monkeypatch.setattr(chat_agent.sys, "platform", "darwin")
    monkeypatch.setattr(chat_agent.subprocess, "run", run)
    monkeypatch.setattr(Path, "stat", metadata)
    monkeypatch.setattr(Path, "resolve", resolve)
    monkeypatch.setattr(chat_agent.os, "access", access)
    return root, probes


@pytest.mark.parametrize("selected", ["/Library/Developer/CommandLineTools",
                                      "/Applications/Xcode.app/Contents/Developer"])
def test_workspace_macos_toolchain_is_read_only_and_keeps_core_isolation(monkeypatch, tmp_path, selected):
    from loopx.capabilities.native_chat.project_context import ChatProjectContexts
    from loopx.control_plane.effect_runtime import effect_runtime_result
    context = ChatProjectContexts([tmp_path], filesystem_scope="workspace_only").available()[0]
    policy = effect_runtime_result("collaboration.project.session_identity", {"context": context})
    original = policy["host_config"]
    snapshot = json.loads(json.dumps(original))
    root, probes = _system_toolchain_fixture(monkeypatch, selected=selected)
    monkeypatch.setenv("DEVELOPER_DIR", "/private/account-toolchain")
    result = chat_agent._workspace_system_tools(original, policy["permissions_profile"])
    profile = result["permissions"][policy["permissions_profile"]]
    assert original == snapshot
    assert profile["filesystem"] == {**snapshot["permissions"][policy["permissions_profile"]]["filesystem"],
                                     str(root): "read"}
    assert profile["network"] == {"enabled": False}
    assert result["skills"] == snapshot["skills"]
    assert result["allow_login_shell"] is False
    assert result["shell_environment_policy"] == {
        **snapshot["shell_environment_policy"],
        "set": {"PATH": str(root / "usr/bin") + ":/usr/bin:/bin:/usr/sbin:/sbin"},
    }
    assert probes[0][0] == ["/usr/bin/xcode-select", "--print-path"]
    assert "DEVELOPER_DIR" not in probes[0][1]["env"]
    assert probes[0][1]["timeout"] == 2


@pytest.mark.parametrize("options", [
    {"selected": "/private/account-toolchain"},
    {"selected": "/Applications/Private.app/Contents/Developer"},
    {"uid": 501}, {"writable": True}, {"symlink": True}, {"mutable_parent": True},
])
def test_workspace_macos_toolchain_rejects_private_or_mutable_dependencies(monkeypatch, options):
    _system_toolchain_fixture(monkeypatch, **options)
    config = {"sentinel": "unchanged"}
    assert chat_agent._workspace_system_tools(config, "profile") is config


@pytest.mark.parametrize("error", [FileNotFoundError(), chat_agent.subprocess.TimeoutExpired("xcode-select", 2)])
def test_workspace_macos_missing_toolchain_keeps_existing_profile(monkeypatch, error):
    monkeypatch.setattr(chat_agent.sys, "platform", "darwin")
    def run(*args, **kwargs):
        raise error
    monkeypatch.setattr(chat_agent.subprocess, "run", run)
    config = {"sentinel": "unchanged"}
    assert chat_agent._workspace_system_tools(config, "profile") is config


def test_non_macos_workspace_does_not_discover_macos_tools(monkeypatch):
    monkeypatch.setattr(chat_agent.sys, "platform", "linux")
    monkeypatch.setattr(chat_agent.subprocess, "run", lambda *args, **kwargs: pytest.fail("unexpected host probe"))
    config = {"sentinel": "unchanged"}
    assert chat_agent._workspace_system_tools(config, "profile") is config


@pytest.mark.parametrize("grant", ["workspace_read", "workspace_write"])
@pytest.mark.parametrize("resume", [False, True])
@pytest.mark.parametrize("public_reader", [False, True])
@pytest.mark.parametrize("tool_options", [
    {},
    {"unsafe_path": "/Library/Developer", "unsafe_kind": "owner"},
    {"unsafe_path": "/Library"},
    {"unsafe_path": "/", "unsafe_kind": "acl"},
    {"selected": "/Applications/Xcode.app/Contents/Developer",
     "unsafe_path": "/Applications/Xcode.app/Contents", "unsafe_kind": "owner"},
    {"selected": "/Applications/Xcode.app/Contents/Developer",
     "unsafe_path": "/Applications/Xcode.app", "unsafe_kind": "symlink"},
    {"selected": "/Applications/Xcode.app/Contents/Developer", "unsafe_path": "/Applications"},
    {"selected": "/Applications/Xcode.app/Contents/Developer",
     "unsafe_path": "/Applications", "unsafe_kind": "acl"},
    {"selected": "/Applications/Xcode.app/Contents/Developer", "unsafe_path": "/"},
])
def test_project_filesystem_scope_is_verified_on_start_resume_and_pinned_per_turn(
        monkeypatch, tmp_path, grant, resume, tool_options, public_reader):
    from loopx.capabilities.native_chat.project_context import ChatProjectContexts
    context = ChatProjectContexts([tmp_path], workspace_grant=grant, filesystem_scope="workspace_only").available()[0]
    monkeypatch.setenv("LOOPX_CHAT_PUBLIC_SOURCE_READ", "on" if public_reader else "off")
    toolchain, _ = _system_toolchain_fixture(monkeypatch, **tool_options)
    safe_toolchain = not tool_options
    verify_managed_reader = safe_toolchain and not public_reader and grant == "workspace_read" and os.name == "posix"
    profile = "loopx_workspace_only_" + ("write" if grant == "workspace_write" else "read")
    previous_reader = {"loopx_public_source_read": {"enabled": True}} if resume and not public_reader else {}
    process = _FakeAppServerProcess(config_response={"config": {
        "features": {"apps": True}, "mcp_servers": {
            "managed_fixture": {"command": "private-command"}, **previous_reader}}},
        thread_response={"thread": {"id": "thread-loopx-chat"},
        "activePermissionProfile": {"id": profile}, "runtimeWorkspaceRoots": [str(tmp_path)]})
    real_which, real_popen = chat_agent.shutil.which, chat_agent.subprocess.Popen
    binary = tmp_path / "native-codex"
    monkeypatch.setattr(chat_agent.shutil, "which", lambda name: str(binary) if name == "codex" else real_which(name))
    launched = []
    monkeypatch.setenv("PRIVATE_FIXTURE_TOKEN", "synthetic-account-secret")
    def popen(command, *args, **kwargs):
        if command[0] != str(binary):
            return real_popen(command, *args, **kwargs)
        launched.append(kwargs["env"])
        return process
    monkeypatch.setattr(chat_agent.subprocess, "Popen", popen)
    session = chat_agent.CodexChatAgentSession.start(codex_bin="codex", work_dir=tmp_path,
        goal_id=None, objective="project", project_context=context, codex_home=tmp_path / "account-codex",
        resume_thread_id="thread-loopx-chat" if resume else None,
        managed_context_reader=verify_managed_reader,
        model="synthetic-model", reasoning_effort="high",
        host_config={"skills": {"include_instructions": True}, "project_doc_max_bytes": 32768,
                     "features": {"apps": True, "shell_tool": True},
                     "mcp_servers": {"caller_fixture": {"enabled": True}},
                     "shell_environment_policy": {"inherit": "all", "include_only": ["*"],
                                                  "set": {"PRIVATE_FIXTURE": "synthetic"}}})
    with closing(session):
        requests = [json.loads(line) for line in process.stdin.getvalue().splitlines()]
        method = "thread/resume" if resume else "thread/start"
        params = next(r["params"] for r in requests if r.get("method") == method)
        assert params["permissions"] == session.permissions_profile == profile
        assert "sandbox" not in params and params["approvalPolicy"] == "never"
        assert params["config"]["permissions"][profile]["network"]["enabled"] is False
        filesystem = params["config"]["permissions"][profile]["filesystem"]
        if safe_toolchain:
            assert filesystem[str(toolchain)] == "read"
        else:
            assert str(toolchain) not in filesystem
        assert params["config"]["default_permissions"] == profile
        assert params["config"]["skills"]["include_instructions"] is False
        assert params["config"]["project_doc_max_bytes"] == 0
        assert params["config"]["features"] == {"apps": False, "shell_tool": True}
        servers = dict(params["config"]["mcp_servers"])
        if public_reader:
            from loopx.extensions import public_source_reader as source_reader
            public = servers.pop("loopx_public_source_read")
            assert public["enabled"] is True and public["env_vars"] == []
            assert public["args"] == ["-I", str(Path(source_reader.__file__).resolve())]
            assert public["enabled_tools"] == ["read_public_url", "read_public_image"]
            assert public["tools"] == {
                "read_public_url": {"approval_mode": "approve"},
                "read_public_image": {"approval_mode": "approve"}}
        assert servers == {
            "managed_fixture": {"enabled": False}, "caller_fixture": {"enabled": False},
            **{name: {"enabled": False} for name in previous_reader}}
        env = launched[0]
        assert "PRIVATE_FIXTURE_TOKEN" not in env
        assert Path(env["CODEX_HOME"]).parent == Path(env["HOME"])
        assert Path(env["HOME"]) != Path.home()
        assert Path(env["CODEX_HOME"]) != tmp_path / "account-codex"
        environment = params["config"]["shell_environment_policy"]
        assert environment["inherit"] == "none"
        assert session.bulk_context_reader is verify_managed_reader
        assert params["config"].get("tool_output_token_limit") == (20000 if verify_managed_reader else None)
        transport_key = "LOOPX_EFFECT_RUNTIME_TRANSPORT"
        assert environment["include_only"] == ["PATH", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM"] + (
            [transport_key] if verify_managed_reader else []
        )
        assert environment["set"].get(transport_key) == ("stdio" if verify_managed_reader else None)
        assert environment["experimental_use_profile"] is False
        expected_path = "/usr/bin:/bin:/usr/sbin:/sbin"
        if safe_toolchain:
            expected_path = str(toolchain / "usr/bin") + ":" + expected_path
        assert environment["set"]["PATH"] == expected_path
        assert environment["set"]["GIT_CONFIG_GLOBAL"] == chat_agent.os.devnull
        assert environment["set"]["GIT_CONFIG_NOSYSTEM"] == "1"
        assert "PRIVATE_FIXTURE" not in environment.get("set", {})
        sent = []
        monkeypatch.setattr(session, "_request", lambda method, params, **kw:
            sent.append((method, params)) or {"turn": {"id": "owned-turn"}})
        monkeypatch.setattr(session, "_next_event", lambda **kw:
            {"method": "turn/completed", "params": {"turn": {"status": "completed"}}})
        session.send("Continue.")
        assert sent[0][1]["permissions"] == profile and "sandboxPolicy" not in sent[0][1]
        prompt = sent[0][1]["input"][0]["text"]
        assert ("mcp__loopx_public_source_read__read_public_url" in prompt) is public_reader
        assert ("mcp__loopx_public_source_read__read_public_image" in prompt) is public_reader
        if public_reader:
            assert "requested version's URL" in prompt and "truncation and read coverage" in prompt
        else:
            assert prompt == chat._turn_prompt("Continue.", context_summary=session.context_summary,
                runtime_profile=session.runtime_profile, project_work=grant == "workspace_write")
        assert sent[0][1]["threadId"] == session.thread_id == "thread-loopx-chat"


@pytest.mark.parametrize("resume", [False, True])
@pytest.mark.parametrize("fault", ["invalid_setting", "missing_dependency", "name_conflict"])
def test_public_reader_rejection_never_dispatches_or_replaces_a_thread(monkeypatch, tmp_path, resume, fault):
    from loopx.capabilities.native_chat import codex_context
    from loopx.capabilities.native_chat.project_context import ChatProjectContexts
    _system_toolchain_fixture(monkeypatch)
    monkeypatch.setenv("LOOPX_CHAT_PUBLIC_SOURCE_READ", "invalid" if fault == "invalid_setting" else "on")
    if fault == "missing_dependency":
        find_spec = codex_context.importlib.util.find_spec
        monkeypatch.setattr(codex_context.importlib.util, "find_spec",
            lambda module: None if module == "mcp" else find_spec(module))
    config = {"mcp_servers": {"loopx_public_source_read": {"enabled": False}}} if fault == "name_conflict" else {}
    process = _FakeAppServerProcess(config_response={"config": config})
    monkeypatch.setattr(chat_agent.shutil, "which", lambda _: "codex")
    monkeypatch.setattr(chat_agent.subprocess, "Popen", lambda *a, **k: process)
    context = ChatProjectContexts([tmp_path], filesystem_scope="workspace_only").available()[0]
    with pytest.raises(chat_agent.CodexChatAgentError, match={
        "invalid_setting": "must be on or off", "missing_dependency": "Install loopx", "name_conflict": "conflicts",
    }[fault]):
        chat_agent.CodexChatAgentSession.start(codex_bin="codex", work_dir=tmp_path, goal_id=None,
            objective="project", project_context=context, codex_home=tmp_path / "account-codex",
            resume_thread_id="thread-loopx-chat" if resume else None,
            model="synthetic-model", reasoning_effort="high")
    methods = [json.loads(line).get("method") for line in process.stdin.getvalue().splitlines()]
    assert "config/read" in methods
    assert not set(methods) & {"thread/start", "thread/resume", "turn/start"}
    assert process.returncode == 0


@pytest.mark.parametrize("resume", [False, True])
def test_host_default_project_does_not_advertise_operator_workspace_reader(monkeypatch, tmp_path, resume):
    from loopx.capabilities.native_chat.project_context import ChatProjectContexts
    monkeypatch.setenv("LOOPX_CHAT_PUBLIC_SOURCE_READ", "on")
    process = _FakeAppServerProcess()
    monkeypatch.setattr(chat_agent.shutil, "which", lambda _: "codex")
    monkeypatch.setattr(chat_agent.subprocess, "Popen", lambda *a, **k: process)
    context = ChatProjectContexts([tmp_path], filesystem_scope="host_default").available()[0]
    session = chat_agent.CodexChatAgentSession.start(codex_bin="codex", work_dir=tmp_path, goal_id=None,
        objective="project", project_context=context, resume_thread_id="thread-loopx-chat" if resume else None,
        model="synthetic-model", reasoning_effort="high")
    with closing(session):
        turns = []
        monkeypatch.setattr(session, "_request", lambda method, params, **kw:
            turns.append(params) or {"turn": {"id": "owned-turn"}})
        monkeypatch.setattr(session, "_next_event", lambda **kw:
            {"method": "turn/completed", "params": {"turn": {"status": "completed"}}})
        session.send("Read the public documentation.")
        assert "loopx_public_source_read" not in turns[0]["input"][0]["text"]
        assert session.permissions_profile is None


@pytest.mark.parametrize("response", [
    {}, {"activePermissionProfile": {"id": "other"}},
    {"activePermissionProfile": {"id": "loopx_workspace_only_write"}},
    {"activePermissionProfile": {"id": "loopx_workspace_only_write"}, "runtimeWorkspaceRoots": ["/other"]},
])
def test_project_filesystem_scope_rejects_missing_or_changed_native_readback_without_fallback(monkeypatch, tmp_path, response):
    from loopx.capabilities.native_chat.project_context import ChatProjectContexts
    process = _FakeAppServerProcess(config_response={"config": {}},
        thread_response={"thread": {"id": "thread-loopx-chat"}, **response})
    real_which, real_popen = chat_agent.shutil.which, chat_agent.subprocess.Popen
    binary = tmp_path / "native-codex"
    monkeypatch.setattr(chat_agent.shutil, "which", lambda name: str(binary) if name == "codex" else real_which(name))
    monkeypatch.setattr(chat_agent.subprocess, "Popen", lambda command, *a, **k:
        process if command[0] == str(binary) else real_popen(command, *a, **k))
    with pytest.raises(chat_agent.CodexChatAgentError, match="did not apply"):
        chat_agent.CodexChatAgentSession.start(codex_bin="codex", work_dir=tmp_path, goal_id=None,
            objective="project", codex_home=tmp_path / "account-codex",
            project_context=ChatProjectContexts([tmp_path], filesystem_scope="workspace_only").available()[0],
            resume_thread_id="thread-loopx-chat", model="synthetic-model", reasoning_effort="high")
    requests = [json.loads(line) for line in process.stdin.getvalue().splitlines()]
    assert sum(r.get("method") == "thread/resume" for r in requests) == 1
    assert not any(r.get("method") in {"thread/start", "turn/start"} for r in requests)
    assert process.returncode == 0


@pytest.mark.parametrize("isolated", [False, True])
def test_project_git_configuration_preserves_local_config_without_account_inheritance(
        monkeypatch, tmp_path, isolated):
    from loopx.capabilities.native_chat.project_context import ChatProjectContexts
    git = chat_agent.shutil.which("git")
    assert git, "real Git is required to qualify workspace tool configuration"
    workspace, account = tmp_path / "workspace", tmp_path / "account"
    workspace.mkdir()
    account.mkdir()
    env = {"PATH": chat_agent.os.defpath, "HOME": str(account),
           "GIT_CONFIG_GLOBAL": chat_agent.os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}

    def run(*args, environment=env):
        return chat_agent.subprocess.run([git, *args], cwd=workspace, env=environment,
            capture_output=True, text=True, check=False)

    assert run("init").returncode == 0
    assert run("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
               "commit", "--allow-empty", "-m", "fixture").returncode == 0
    expected_head = run("rev-parse", "HEAD").stdout.strip()
    assert run("config", "--local", "fixture.origin", "workspace").returncode == 0
    # Reading account configuration must fail the control case. A safe profile
    # succeeds without reading or relaxing access to that configuration.
    (account / ".gitconfig").write_text("not valid Git configuration\n")
    control_env = {key: value for key, value in env.items() if key != "GIT_CONFIG_GLOBAL"}
    assert run("rev-parse", "HEAD", environment=control_env).returncode != 0

    monkeypatch.setattr(chat_agent.sys, "platform", "linux")
    profile = "loopx_workspace_only_write"
    process = _FakeAppServerProcess(config_response={"config": {}},
        thread_response={"thread": {"id": "thread-loopx-chat"},
                         "activePermissionProfile": {"id": profile},
                         "runtimeWorkspaceRoots": [str(workspace)],
                         "sandbox": {"type": "workspaceWrite", "writableRoots": [str(workspace / ".git")]}})
    real_which, real_popen = chat_agent.shutil.which, chat_agent.subprocess.Popen
    binary = tmp_path / "native-codex"
    monkeypatch.setattr(chat_agent.shutil, "which", lambda name:
        str(binary) if name == "codex" else real_which(name))
    monkeypatch.setattr(chat_agent.subprocess, "Popen", lambda command, *a, **kw:
        process if command[0] == str(binary) else real_popen(command, *a, **kw))
    host_config = {"features": {"apps": True},
                   "mcp_servers": {"private_fixture": {"enabled": True}},
                   "shell_environment_policy": {"set": {"FIXTURE_SETTING": "preserved"}}}
    snapshot = json.loads(json.dumps(host_config))
    context = ChatProjectContexts([workspace], filesystem_scope=(
        "workspace_only" if isolated else "host_default")).available()[0]
    session = chat_agent.CodexChatAgentSession.start(codex_bin="codex", work_dir=workspace,
        goal_id=None, objective="project", project_context=context,
        codex_home=tmp_path / "account-codex", host_config=host_config)
    with closing(session):
        request = next(json.loads(line) for line in process.stdin.getvalue().splitlines()
                       if json.loads(line).get("method") == "thread/start")
        policy = request["params"]["config"]["shell_environment_policy"]
        settings = policy["set"]
        assert host_config == snapshot
        if isolated:
            assert request["params"]["config"]["features"]["apps"] is False
            assert request["params"]["config"]["mcp_servers"]["private_fixture"] == {"enabled": False}
            # Codex filters include_only after applying set, including on
            # resumed threads. The resulting tool environment must retain the
            # host's two public Git settings, without inheriting account state.
            tool_env = {key: value for key, value in settings.items()
                        if key in policy["include_only"]}
            assert set(tool_env) == {"PATH", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM"}
            assert run("--version", environment=tool_env).returncode == 0
            assert run("rev-parse", "HEAD", environment=tool_env).stdout.strip() == expected_head
            assert run("config", "--get", "fixture.origin", environment=tool_env).stdout.strip() == "workspace"
        else:
            assert request["params"]["config"]["features"] == snapshot["features"]
            assert request["params"]["config"]["mcp_servers"] == snapshot["mcp_servers"]
            assert settings == snapshot["shell_environment_policy"]["set"]
            assert run("rev-parse", "HEAD", environment={**control_env, **settings}).returncode != 0


@pytest.mark.parametrize("resume", [False, True])
@pytest.mark.parametrize("skills", ["absent", "directory", "symlink", "parent-symlink"])
@pytest.mark.parametrize("metadata,grant", [
    ("directory", "workspace_write"), ("directory", "workspace_read"),
    ("symlink", "workspace_write"), ("worktree", "workspace_write"),
])
def test_owner_project_git_writes_use_native_permissions_without_isolated_account(
        monkeypatch, tmp_path, resume, metadata, grant, skills):
    from loopx.capabilities.native_chat.project_context import ChatProjectContexts
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    foreign = tmp_path / "foreign"
    foreign.mkdir()
    git = workspace / ".git"
    if metadata == "directory":
        git.mkdir()
    elif metadata == "symlink":
        git.symlink_to(foreign, target_is_directory=True)
    else:
        git.write_text(f"gitdir: {foreign}\n")
    if skills == "parent-symlink":
        (foreign / "skills").mkdir()
        (workspace / ".codex").symlink_to(foreign, target_is_directory=True)
    elif skills != "absent":
        (workspace / ".codex").mkdir()
        if skills == "directory":
            (workspace / ".codex" / "skills").mkdir()
        else:
            (workspace / ".codex" / "skills").symlink_to(foreign, target_is_directory=True)
    enabled = metadata == "directory" and grant == "workspace_write"
    expected_roots = [str(git)] if enabled else []
    if enabled and skills == "directory":
        expected_roots.append(str(workspace / ".codex" / "skills"))
    approved = str(workspace / "existing")
    settings = {"writable_roots": [approved], "network_access": True, "exclude_slash_tmp": True}
    process = _FakeAppServerProcess(config_response={"config": {"sandbox_workspace_write": settings}}, thread_response={
        "thread": {"id": "thread-loopx-chat"},
        "sandbox": {"type": "workspaceWrite", "writableRoots": [approved, *expected_roots]},
    })
    monkeypatch.setenv("SYNTHETIC_OWNER_ENV", "retained")
    launched = []
    _stub_app_server_process(monkeypatch, process, launched=launched)
    host_config = {"features": {"apps": True}, "mcp_servers": {"owner": {"enabled": True}}}
    original_config = json.loads(json.dumps(host_config))
    home = tmp_path / "owner-codex"
    context = ChatProjectContexts([workspace], workspace_grant=grant).available()[0]
    session = chat_agent.CodexChatAgentSession.start(codex_bin="codex", work_dir=workspace,
        goal_id=None, objective="project", project_context=context, codex_home=home,
        model="synthetic-model", reasoning_effort="high", host_config=host_config,
        resume_thread_id="thread-loopx-chat" if resume else None)
    with closing(session):
        requests = [json.loads(line) for line in process.stdin.getvalue().splitlines()]
        start = next(r["params"] for r in requests if r.get("method") in {"thread/start", "thread/resume"})
        assert start["approvalPolicy"] == "never"
        assert "permissions" not in start
        assert session.permissions_profile is None
        assert start["sandbox"] == ("workspace-write" if grant == "workspace_write" else "read-only")
        if enabled:
            assert start["config"]["sandbox_workspace_write"] == {
                **settings, "writable_roots": [approved, *expected_roots]}
        else:
            assert "sandbox_workspace_write" not in start["config"]
        assert host_config == original_config
        assert start["config"]["features"] == original_config["features"]
        assert start["config"]["mcp_servers"] == original_config["mcp_servers"]
        assert launched[0]["env"]["CODEX_HOME"] == str(home)
        assert launched[0]["env"]["SYNTHETIC_OWNER_ENV"] == "retained"
        assert not session._host_model_auth
        sent = []
        monkeypatch.setattr(session, "_request", lambda method, params, **kw:
            sent.append(params) or {"turn": {"id": "owned-turn"}})
        monkeypatch.setattr(session, "_next_event", lambda **kw:
            {"method": "turn/completed", "params": {"turn": {"status": "completed"}}})
        session.send("Perform the authorized repository update.")
        assert "permissions" not in sent[0]
        assert sent[0]["threadId"] == "thread-loopx-chat"


@pytest.mark.parametrize("fault", ["invalid-roots", "missing-root", "foreign-root", "wrong-policy", "invalid-native-roots", "missing-skills-root"])
def test_owner_git_permissions_require_valid_configuration_and_native_readback(monkeypatch, tmp_path, fault):
    from loopx.capabilities.native_chat.project_context import ChatProjectContexts
    (tmp_path / ".git").mkdir()
    if fault == "missing-skills-root":
        (tmp_path / ".codex" / "skills").mkdir(parents=True)
    process = _FakeAppServerProcess(
        config_response={"config": {"sandbox_workspace_write": {"writable_roots": "invalid"}}
                         if fault == "invalid-roots" else {"sandbox_workspace_write": None}},
        thread_response={"thread": {"id": "thread-loopx-chat"},
                         "sandbox": {"type": "readOnly" if fault == "wrong-policy" else "workspaceWrite",
                                     "writableRoots": (str(tmp_path / ".git") if fault == "invalid-native-roots"
                                                       else [str(tmp_path / ".git")] if fault == "missing-skills-root"
                                                       else ["/other"] if fault == "foreign-root" else [])}})
    _stub_app_server_process(monkeypatch, process)
    with pytest.raises(chat_agent.CodexChatAgentError, match="Invalid|did not apply"):
        chat_agent.CodexChatAgentSession.start(codex_bin="codex", work_dir=tmp_path,
            goal_id=None, objective="project", project_context=ChatProjectContexts([tmp_path]).available()[0],
            model="synthetic-model", reasoning_effort="high")
    methods = [json.loads(line).get("method") for line in process.stdin.getvalue().splitlines()]
    assert "turn/start" not in methods
    if fault == "invalid-roots":
        assert "thread/start" not in methods
    assert process.returncode == 0


@pytest.mark.parametrize(
    "scripted_turns",
    [
        [{"text": ""}],
        [{"text": "   "}],
    ],
)
def test_claude_code_rejects_successful_process_without_a_response(
    tmp_path: Path,
    scripted_turns: list[dict[str, object]],
) -> None:
    from loopx.hosts.oar_client import OarSessionClient

    client = OarSessionClient(
        runtime_dir=tmp_path / "oar-host",
        idle_ms=30_000,
        allow_scripted_runtime=True,
    )
    opened = client.open_session(
        {
            "runtimeId": "scripted",
            "cwd": str(tmp_path),
            "permissionMode": "read_only",
            "scriptedTurns": scripted_turns,
        }
    )
    adapter = chat_providers.ClaudeCodeAdapter(
        claude_bin="claude",
        work_dir=tmp_path,
        session_id="session-fixture",
        oar_client=client,
        oar_runtime_id="scripted",
    )
    adapter._oar_session_key = str(opened["session_key"])
    events: list[tuple[str, dict[str, object]]] = []

    try:
        with pytest.raises(chat_agent.CodexChatAgentError) as caught:
            adapter.start_turn(
                "Reply briefly.",
                lambda kind, payload: events.append((kind, payload)),
            )
    finally:
        adapter.close_session()
        client.shutdown()
        client.close_transport()

    assert caught.value.error_code == "provider_empty_response"
    assert not any(kind == "answer.final" for kind, _ in events)
    assert adapter.resumed is False


@pytest.mark.parametrize(
    "scripted_turns",
    [
        [{"text": "Completed."}],
        [{"chunks": ["Comp", "leted."]}],
    ],
)
def test_claude_code_accepts_a_nonempty_response_event(
    tmp_path: Path,
    scripted_turns: list[dict[str, object]],
) -> None:
    from loopx.hosts.oar_client import OarSessionClient

    client = OarSessionClient(
        runtime_dir=tmp_path / "oar-host",
        idle_ms=30_000,
        allow_scripted_runtime=True,
    )
    opened = client.open_session(
        {
            "runtimeId": "scripted",
            "cwd": str(tmp_path),
            "permissionMode": "read_only",
            "scriptedTurns": scripted_turns,
        }
    )
    expected_native_id = str(opened["native_session_id"])
    adapter = chat_providers.ClaudeCodeAdapter(
        claude_bin="claude",
        work_dir=tmp_path,
        session_id="session-fixture",
        oar_client=client,
        oar_runtime_id="scripted",
    )
    adapter._oar_session_key = str(opened["session_key"])
    events: list[tuple[str, dict[str, object]]] = []

    try:
        response = adapter.start_turn(
            "Reply briefly.",
            lambda kind, payload: events.append((kind, payload)),
        )
    finally:
        adapter.close_session()
        client.shutdown()
        client.close_transport()

    assert response["message"] == "Completed."
    assert sum(kind == "answer.final" for kind, _ in events) == 1
    assert adapter.session_id == expected_native_id
    assert adapter.resumed is True


def test_codex_chat_app_server_stdio_uses_utf8(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    launch_options: dict[str, object] = {}

    def fake_popen(command: list[str], **kwargs: object) -> _FakeAppServerProcess:
        assert command == ["codex", "app-server", "--listen", "stdio://"]
        launch_options.update(kwargs)
        return _FakeAppServerProcess()

    monkeypatch.setattr(chat_agent.shutil, "which", lambda _binary: "codex")
    monkeypatch.setattr(chat_agent.subprocess, "Popen", fake_popen)

    session = chat_agent.CodexChatAgentSession.start(
        codex_bin="codex",
        work_dir=tmp_path,
        goal_id="loopx-chat-smoke",
        objective="Keep multilingual chat transport stable.",
    )
    with closing(session):
        assert launch_options["encoding"] == "utf-8"


@pytest.mark.parametrize(
    ("item", "expected_activity"),
    [
        ({"type": "userMessage"}, "Agent 已收到消息"),
        ({"type": "agentMessage"}, "Agent 正在生成回答"),
        ({"type": "commandExecution"}, "Agent 正在执行命令"),
        ({"type": "reasoning"}, "Agent 正在思考"),
        ({"type": "contextCompaction"}, "Agent 正在压缩会话上下文"),
        ({"type": "mcpToolCall"}, "Agent 正在调用工具"),
        ({"type": "futureItem", "text": "private-fixture-content"}, "Agent 正在处理"),
        ({}, "Agent 正在处理"),
    ],
)
def test_turn_activity_does_not_invent_goal_reads_or_successful_checks(
    monkeypatch,
    tmp_path,
    item,
    expected_activity,
):
    session = chat_agent.CodexChatAgentSession(
        process=_FakeAppServerProcess(),
        messages=queue.Queue(),
        thread_id="thread-fixture",
        work_dir=tmp_path,
    )
    upstream = iter(
        [
            {"method": "turn/started", "params": {"turn": {"id": "turn-fixture"}}},
            {"method": "item/started", "params": {"item": item}},
            # Completion can mean a failed command or receipt of a user message;
            # neither is evidence that a Goal check passed.
            {
                "method": "item/completed",
                "params": {"item": {**item, "status": "failed"}},
            },
            {"method": "item/agentMessage/delta", "params": {"delta": "Ready."}},
            {"method": "turn/completed", "params": {"turn": {"status": "completed"}}},
        ]
    )
    monkeypatch.setattr(
        session, "_request", lambda *a, **kw: {"turn": {"id": "turn-fixture"}}
    )
    monkeypatch.setattr(session, "_next_event", lambda **kw: next(upstream))
    events = []
    session.send(
        "Reply briefly.", on_event=lambda kind, payload: events.append((kind, payload))
    )
    phases = [p for kind, p in events if kind == "agent.phase"]
    assert phases[1]["label"] == expected_activity
    assert phases[0]["label"] == "Agent 已开始处理"
    assert phases[2]["label"] == (
        "Agent 会话上下文压缩已结束" if item.get("type") == "contextCompaction"
        else "Agent 返回了处理状态"
    )
    assert not any("检查" in p["label"] or "Goal" in p["label"] for p in phases)
    assert "private-fixture-content" not in json.dumps(phases)
    assert any(kind == "answer.delta" and p["text"] == "Ready." for kind, p in events)


@pytest.mark.parametrize("execution_mode", [False, True])
def test_turn_activity_steps_merge_started_and_completed_items(monkeypatch, tmp_path, execution_mode):
    session = chat_agent.CodexChatAgentSession(
        process=_FakeAppServerProcess(),
        messages=queue.Queue(),
        thread_id="thread-fixture",
        work_dir=tmp_path,
        execution_mode=execution_mode,
    )
    command = {"type": "commandExecution", "id": "exec-1", "status": "inProgress",
               "command": f"/bin/zsh -lc 'cat {tmp_path}/notes.md'",
               "commandActions": [{"type": "read", "command": "cat notes.md", "name": "notes.md", "path": str(tmp_path / "notes.md")}]}
    upstream = iter([
        {"method": "turn/started", "params": {"turn": {"id": "turn-fixture"}}},
        {"method": "item/started", "params": {"item": {"type": "reasoning", "id": "rs_1", "summary": [], "content": []}}},
        {"method": "item/reasoning/summaryTextDelta", "params": {"itemId": "rs_1", "delta": "Checking the available notes.", "summaryIndex": 0}},
        {"method": "item/reasoning/textDelta", "params": {"itemId": "rs_1", "delta": "Read the notes first.", "contentIndex": 0}},
        {"method": "item/completed", "params": {"item": {"type": "reasoning", "id": "rs_1", "summary": ["Checking the available notes."], "content": ["Read the notes first."]}}},
        {"method": "item/started", "params": {"item": command}},
        {"method": "item/completed", "params": {"item": {**command, "status": "completed", "exitCode": 0, "durationMs": 5,
                                                         "aggregatedOutput": "private-output-fixture"}}},
        {"method": "item/agentMessage/delta", "params": {"delta": "Ready."}},
        {"method": "turn/completed", "params": {"turn": {"status": "completed"}}},
    ])
    requests = []
    monkeypatch.setattr(session, "_request", lambda method, params, **kw:
        requests.append((method, params)) or {"turn": {"id": "turn-fixture"}})
    monkeypatch.setattr(session, "_next_event", lambda **kw: next(upstream))
    events = []
    session.send("Reply briefly.", on_event=lambda kind, payload: events.append((kind, payload)))
    # The versioned app-server API accepts a per-Turn summary override, which
    # also replaces an inherited `none` on resumed Chat threads. Worker hosts
    # must keep their own summary policy, independent of this Chat default.
    assert len(requests) == 1 and requests[0][0] == "turn/start"
    assert requests[0][1].get("summary") == (None if execution_mode else "concise")
    steps = [p["step"] for kind, p in events if kind == "agent.phase" and "step" in p]
    assert [(s["id"], s["state"]) for s in steps] == [
        ("rs_1", "running"), ("rs_1", "completed"), ("exec-1", "running"), ("exec-1", "completed")]
    # This immediate delta stays within the existing display throttle; the
    # authoritative completion still retains its public summary.
    assert steps[1]["reasoning_summary"] is True and steps[1]["title"] == "Checking the available notes."
    assert "Read the notes first." not in json.dumps(events)
    assert (steps[3]["verb"], steps[3]["title"], steps[3]["exit_code"]) == ("read", "notes.md", 0)
    assert steps[3]["detail"] == "cat notes.md"
    serialized = json.dumps(events)
    assert str(tmp_path) not in serialized and "private-output-fixture" not in serialized
    labels = [p["label"] for kind, p in events if kind == "agent.phase"]
    assert labels[:3] == ["Agent 已开始处理", "Agent 正在思考", "Agent 返回了处理状态"], "Legacy labels stay for older clients"


def test_codex_chat_pins_explicit_home_in_child_environment(monkeypatch, tmp_path):
    options = {}

    def popen(command, **kwargs):
        options.update(kwargs)
        return _FakeAppServerProcess()

    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "ambient"))
    monkeypatch.setattr(chat_agent.shutil, "which", lambda _: "codex")
    monkeypatch.setattr(chat_agent.subprocess, "Popen", popen)
    session = chat_agent.CodexChatAgentSession.start(
        codex_bin="codex",
        work_dir=tmp_path,
        goal_id="fixture",
        objective="fixture",
        codex_home=tmp_path / "bound",
    )
    with closing(session):
        assert options["env"]["CODEX_HOME"] == str((tmp_path / "bound").resolve())
        assert chat_agent.os.environ["CODEX_HOME"] == str(tmp_path / "ambient")


@pytest.mark.parametrize("provider", ["openai", "fixture-api-relay"])
def test_resumed_chat_follows_native_account_route_without_replaying(monkeypatch, tmp_path, provider):
    process = _FakeAppServerProcess(config_response={"config": {"model_provider": provider}},
        model_provider=provider, thread_id="original-thread")
    monkeypatch.delenv("LOOPX_CHAT_CODEX_MODEL_PROVIDER", raising=False)
    monkeypatch.setattr(chat_agent.shutil, "which", lambda _: "codex")
    monkeypatch.setattr(chat_agent.subprocess, "Popen", lambda *a, **k: process)
    session = chat_agent.CodexChatAgentSession.start(codex_bin="codex", work_dir=tmp_path,
        goal_id="fixture", objective="fixture", resume_thread_id="original-thread",
        codex_home=tmp_path / "original-home")
    with closing(session):
        packets = [json.loads(line) for line in process.stdin.getvalue().splitlines()]
        resume = next(p["params"] for p in packets if p.get("method") == "thread/resume")
        assert resume["threadId"] == "original-thread" and resume["modelProvider"] == provider
        assert resume["sandbox"] == "read-only" and resume["approvalPolicy"] == "never"
        assert not any(p.get("method") in {"thread/start", "turn/start", "account/login/start"} for p in packets)


def test_native_route_readback_mismatch_blocks_dispatch(monkeypatch, tmp_path):
    process = _FakeAppServerProcess(config_response={"config": {"model_provider": "openai"}},
        model_provider="old-api-relay", thread_id="original-thread")
    monkeypatch.delenv("LOOPX_CHAT_CODEX_MODEL_PROVIDER", raising=False)
    monkeypatch.setattr(chat_agent.shutil, "which", lambda _: "codex")
    monkeypatch.setattr(chat_agent.subprocess, "Popen", lambda *a, **k: process)
    with pytest.raises(chat_agent.CodexChatAgentError, match="requested conversation provider"):
        chat_agent.CodexChatAgentSession.start(codex_bin="codex", work_dir=tmp_path,
            goal_id="fixture", objective="fixture", resume_thread_id="original-thread")
    assert process.returncode == 0
    assert not any(json.loads(line).get("method") == "turn/start" for line in process.stdin.getvalue().splitlines())


def test_codex_chat_provider_override_resumes_original_thread_and_preserves_policy(monkeypatch, tmp_path):
    process = _FakeAppServerProcess(model_provider="fixture-http", thread_id="original-thread")
    monkeypatch.setenv("LOOPX_CHAT_CODEX_MODEL_PROVIDER", "fixture-http")
    monkeypatch.setattr(chat_agent.shutil, "which", lambda _: "codex")
    monkeypatch.setattr(chat_agent.subprocess, "Popen", lambda *a, **k: process)
    session = chat_agent.CodexChatAgentSession.start(
        codex_bin="codex", work_dir=tmp_path, goal_id="fixture", objective="fixture",
        resume_thread_id="original-thread", model="fixture-model", reasoning_effort="high",
        codex_home=tmp_path / "original-home",
    )
    with closing(session):
        packets = [json.loads(line) for line in process.stdin.getvalue().splitlines()]
        resume = next(p for p in packets if p.get("method") == "thread/resume")
        assert resume["params"]["threadId"] == "original-thread"
        assert resume["params"]["modelProvider"] == "fixture-http"
        assert resume["params"]["model"] == "fixture-model"
        assert resume["params"]["config"]["model_reasoning_effort"] == "high"
        assert resume["params"]["sandbox"] == "read-only"
        assert resume["params"]["approvalPolicy"] == "never"
        assert not any(p.get("method") in {"thread/start", "turn/start"} for p in packets)


@pytest.mark.parametrize("actual", [None, "different-provider"])
def test_codex_chat_provider_override_refuses_unconfirmed_native_selection(monkeypatch, tmp_path, actual):
    process = _FakeAppServerProcess(model_provider=actual)
    monkeypatch.setenv("LOOPX_CHAT_CODEX_MODEL_PROVIDER", "fixture-http")
    monkeypatch.setattr(chat_agent.shutil, "which", lambda _: "codex")
    monkeypatch.setattr(chat_agent.subprocess, "Popen", lambda *a, **k: process)
    with pytest.raises(chat_agent.CodexChatAgentError, match="requested conversation provider"):
        chat_agent.CodexChatAgentSession.start(
            codex_bin="codex", work_dir=tmp_path, goal_id="fixture", objective="fixture",
            resume_thread_id="original-thread", model="fixture-model", reasoning_effort="high",
        )
    assert process.returncode == 0
    packets = [json.loads(line) for line in process.stdin.getvalue().splitlines()]
    assert not any(p.get("method") in {"thread/start", "turn/start"} for p in packets)


def test_chat_provider_override_does_not_select_managed_goal_executor_provider(monkeypatch, tmp_path):
    process = _FakeAppServerProcess()
    monkeypatch.setenv("LOOPX_CHAT_CODEX_MODEL_PROVIDER", "fixture-http")
    monkeypatch.setattr(chat_agent.shutil, "which", lambda _: "codex")
    monkeypatch.setattr(chat_agent.subprocess, "Popen", lambda *a, **k: process)
    session = chat_agent.CodexChatAgentSession.start(
        codex_bin="codex", work_dir=tmp_path, goal_id="fixture", objective="fixture",
        execution_mode=True,
    )
    with closing(session):
        packets = [json.loads(line) for line in process.stdin.getvalue().splitlines()]
        start = next(p for p in packets if p.get("method") == "thread/start")
        assert "modelProvider" not in start["params"]


@pytest.mark.parametrize("missing", [
    None, "threadId", "id", "status", "unknown", "compaction", "start", "superseded", "reentered", "rebound",
])
def test_native_task_only_confirms_a_bound_completion(monkeypatch, tmp_path, missing):
    from loopx.capabilities.native_chat.codex_task_fold import prepare_codex_task_fold
    from loopx.control_plane.turn_driver.todo_unit_settlement import NativeFoldRequest

    session = chat_agent.CodexChatAgentSession(
        process=_FakeAppServerProcess(), messages=queue.Queue(), thread_id="thread-fixture",
        work_dir=tmp_path, _launch_guard=contextlib.nullcontext,
    )
    params = {"threadId": session.thread_id, "turnId": "turn-fixture"}
    terminal = {"threadId": session.thread_id, "turn": {"id": "turn-fixture", "status": "completed"}}
    sample = {"last": {"totalTokens": 90}, "total": {"totalTokens": 400}, "modelContextWindow": 120}
    events = [{"method": "thread/tokenUsage/updated", "params": {**params, "tokenUsage": sample}}]
    if missing == "compaction":
        events.append({"method": "item/completed", "params": {**params, "item": {"type": "contextCompaction"}}})
    elif missing == "unknown":
        terminal["turn"]["status"] = "unknown"
    elif missing == "start":
        events.insert(0, {"method": "turn/started", "params": params})
    elif missing in {"threadId", "id", "status"}:
        (terminal if missing == "threadId" else terminal["turn"]).pop(missing)
    events.extend([
        {"method": "item/agentMessage/delta", "params": {**params, "delta": "Result retained."}},
        {"method": "turn/completed", "params": terminal},
    ])
    def next_event(**kwargs):
        event = events.pop(0)
        if missing == "superseded" and event["method"] == "turn/completed":
            session.current_turn_id = "other-turn"
        return event

    def publish(kind, payload):
        if kind == "answer.final":
            if missing == "reentered":
                session.current_turn_id = "next-turn"
            elif missing == "rebound":
                session.thread_id = "other-thread"

    start = {} if missing == "start" else {"turn": {"id": "turn-fixture"}}
    monkeypatch.setattr(session, "_request", lambda *a, **kw: start)
    monkeypatch.setattr(session, "_next_event", next_event)
    anchors = []
    request = NativeFoldRequest({}, fold={}, record_anchor=anchors.append, record_projection=pytest.fail)
    prompt, observe = prepare_codex_task_fold(session, request, "Review the result.")
    confirmed = []

    def confirm(turn, usage):
        assert session.current_turn_id == ""
        confirmed.append(turn)
        observe(turn, usage)

    response = chat_runtime.CodexAppServerAdapter(session).start_native_task_turn(
        prompt, publish, {"type": "readOnly", "networkAccess": False}, on_task_completed=confirm,
    )
    assert response["message"] == "Result retained."
    expected_active = {"reentered": "next-turn", "superseded": "other-turn"}
    assert session.current_turn_id == expected_active.get(missing, "")
    assert confirmed == (["turn-fixture"] if missing is None else [])
    assert anchors == ([{
        "before_turn_id": "turn-fixture",
        "native_session_sha256": hashlib.sha256(b"thread-fixture").hexdigest(),
        "native_input_sha256": hashlib.sha256(prompt.encode()).hexdigest(),
        "context_tokens": 90,
        "context_window": 120,
    }] if missing is None else [])


@pytest.mark.parametrize("commentary", ["I will read the context.", '{"answer":"not-final"}'])
@pytest.mark.parametrize("final_phase", [None, "final_answer"])
def test_structured_turn_uses_completed_answer_not_commentary_or_partial_deltas(
    monkeypatch, tmp_path, commentary, final_phase,
):
    session = chat_agent.CodexChatAgentSession(
        process=_FakeAppServerProcess(), messages=queue.Queue(), thread_id="thread-fixture",
        work_dir=tmp_path, execution_mode=True,
    )
    params = {"threadId": "thread-fixture", "turnId": "turn-fixture"}
    final = {"type": "agentMessage", "text": '{"answer":"actual"}'}
    if final_phase is not None:
        final["phase"] = final_phase
    upstream = iter([
        {"method": "item/agentMessage/delta", "params": {**params, "delta": commentary}},
        {"method": "item/completed", "params": {**params, "item": {
            "type": "agentMessage", "phase": "commentary", "text": commentary}}},
        {"method": "item/agentMessage/delta", "params": {**params, "delta": '{"answer":'}},
        {"method": "item/completed", "params": {**params, "item": final}},
        {"method": "turn/completed", "params": {"turn": {"status": "completed"}}},
    ])
    monkeypatch.setattr(session, "_request", lambda *a, **kw: {"turn": {"id": "turn-fixture"}})
    monkeypatch.setattr(session, "_next_event", lambda **kw: next(upstream))
    assert session.send("Return the structured result.", output_schema={"type": "object"}) == {"answer": "actual"}


@pytest.mark.parametrize("phase", ["commentary", "futurePhase", []])
def test_structured_turn_cannot_promote_nonfinal_json_to_a_final_result(monkeypatch, tmp_path, phase):
    session = chat_agent.CodexChatAgentSession(
        process=_FakeAppServerProcess(), messages=queue.Queue(), thread_id="thread-fixture",
        work_dir=tmp_path, execution_mode=True,
    )
    upstream = iter([
        {"method": "item/agentMessage/delta", "params": {"delta": '{"answer":"not-final"}'}},
        {"method": "item/completed", "params": {"item": {
            "type": "agentMessage", "phase": phase, "text": '{"answer":"not-final"}'}}},
        {"method": "turn/completed", "params": {"turn": {"status": "completed"}}},
    ])
    monkeypatch.setattr(session, "_request", lambda *a, **kw: {"turn": {"id": "turn-fixture"}})
    monkeypatch.setattr(session, "_next_event", lambda **kw: next(upstream))
    with pytest.raises(chat_agent.CodexChatAgentError, match="structured output"):
        session.send("Return the structured result.", output_schema={"type": "object"})


@pytest.mark.parametrize("final_phase", [None, "final_answer"])
def test_ordinary_turn_compact_answer_uses_final_item_not_commentary(monkeypatch, tmp_path, final_phase):
    session = chat_agent.CodexChatAgentSession(
        process=_FakeAppServerProcess(), messages=queue.Queue(), thread_id="thread-fixture",
        work_dir=tmp_path,
    )
    final_text = 'Actual answer.\n<loopx-review-json>{"message":"","proposals":[]}</loopx-review-json>'
    final = {"type": "agentMessage", "text": final_text}
    if final_phase is not None:
        final["phase"] = final_phase
    upstream = iter([
        {"method": "item/agentMessage/delta", "params": {"delta": "I will check."}},
        {"method": "item/completed", "params": {"item": {
            "type": "agentMessage", "phase": "commentary", "text": "I will check."}}},
        {"method": "item/agentMessage/delta", "params": {"delta": "Actual ans"}},
        {"method": "item/completed", "params": {"item": final}},
        {"method": "turn/completed", "params": {"turn": {"status": "completed"}}},
    ])
    monkeypatch.setattr(session, "_request", lambda *a, **kw: {"turn": {"id": "turn-fixture"}})
    monkeypatch.setattr(session, "_next_event", lambda **kw: next(upstream))
    events = []
    response = session.send("Answer.", on_event=lambda kind, data: events.append((kind, data)))
    assert response["message"] == "Actual answer."
    assert not any(kind == "protocol.warning" for kind, _ in events)
    assert events[-1] == ("answer.final", {"response": response})


def test_ordinary_turn_cannot_adopt_a_commentary_envelope(monkeypatch, tmp_path):
    session = chat_agent.CodexChatAgentSession(
        process=_FakeAppServerProcess(), messages=queue.Queue(), thread_id="thread-fixture",
        work_dir=tmp_path,
    )
    text = 'Plan.\n<loopx-review-json>{"message":"","proposals":[{"kind":"todo","text":"must not run"}]}</loopx-review-json>'
    upstream = iter([
        {"method": "item/agentMessage/delta", "params": {"delta": text}},
        {"method": "item/completed", "params": {"item": {
            "type": "agentMessage", "phase": "commentary", "text": text}}},
        {"method": "turn/completed", "params": {"turn": {"status": "completed"}}},
    ])
    monkeypatch.setattr(session, "_request", lambda *a, **kw: {"turn": {"id": "turn-fixture"}})
    monkeypatch.setattr(session, "_next_event", lambda **kw: next(upstream))
    response = session.send("Answer.")
    assert response["message"] == ""
    assert response["proposals"] == []


@pytest.mark.parametrize("public_reader", [False, True])
def test_trusted_manager_profile_reaches_app_server_and_turn_prompt(
    monkeypatch,
    tmp_path,
    public_reader,
):
    monkeypatch.setenv("LOOPX_CHAT_PUBLIC_SOURCE_READ", "on" if public_reader else "off")
    monkeypatch.setenv("LOOPX_EXECUTION_ENGINE", "oar")
    monkeypatch.setenv("LOOPX_OAR_CODEX_CHAT", "1")
    monkeypatch.setattr("loopx.chat.oar_codex_chat._codex_binary_supports_oar", lambda *a, **kw: True)
    monkeypatch.setattr("loopx.chat.oar_codex_chat.default_oar_client",
                        lambda: pytest.fail("trusted-owner Chat needs its native sandbox"))
    process = _FakeAppServerProcess()
    monkeypatch.setattr(chat_agent.shutil, "which", lambda _: "codex")
    monkeypatch.setattr(chat_agent.subprocess, "Popen", lambda *a, **k: process)
    session = chat_agent.CodexChatAgentSession.start(
        codex_bin="codex",
        work_dir=tmp_path,
        goal_id="loopx-manager",
        objective="global",
        runtime_profile="trusted_owner",
    )
    with closing(session):
        requests = [json.loads(line) for line in process.stdin.getvalue().splitlines()]
        start = next(row for row in requests if row["method"] == "thread/start")
        assert start["params"]["sandbox"] == "danger-full-access"

        turns = []

        def request(method, params, **kwargs):
            turns.append((method, params))
            return {"turn": {"id": "fixture-turn"}}

        monkeypatch.setattr(session, "_request", request)
        monkeypatch.setattr(
            session,
            "_next_event",
            lambda **kwargs: {
                "method": "turn/completed",
                "params": {"turn": {"status": "completed"}},
            },
        )
        session.send("Inspect and repair the project.")
        prompt = turns[0][1]["input"][0]["text"]
        assert "effective runtime profile is trusted_owner" in prompt
        assert "Do not edit files" not in prompt
        assert "loopx_public_source_read" not in prompt
        assert "For bounded workspace edits" in prompt


@pytest.mark.parametrize(
    ("runtime_profile", "sandbox"),
    [
        ("restricted", "workspace-write"),
        ("restricted", "danger-full-access"),
        ("trusted_owner", "read-only"),
        ("trusted_owner", "workspace-write"),
    ],
)
def test_manager_profile_rejects_mismatched_sandbox_before_app_server_start(
    monkeypatch,
    tmp_path,
    runtime_profile,
    sandbox,
):
    started = False

    def popen(*args, **kwargs):
        nonlocal started
        started = True
        return _FakeAppServerProcess()

    monkeypatch.setattr(chat_agent.shutil, "which", lambda _: "codex")
    monkeypatch.setattr(chat_agent.subprocess, "Popen", popen)

    with pytest.raises(ValueError, match="does not match"):
        chat_agent.CodexChatAgentSession.start(
            codex_bin="codex",
            work_dir=tmp_path,
            goal_id="loopx-manager",
            objective="global",
            runtime_profile=runtime_profile,
            sandbox=sandbox,
        )

    assert started is False


def test_app_server_adapter_cannot_bypass_manager_profile_sandbox_binding(
    monkeypatch,
    tmp_path,
):
    started = False

    def popen(*args, **kwargs):
        nonlocal started
        started = True
        return _FakeAppServerProcess()

    monkeypatch.setattr(chat_agent.shutil, "which", lambda _: "codex")
    monkeypatch.setattr(chat_agent.subprocess, "Popen", popen)

    with pytest.raises(ValueError, match="does not match"):
        chat_runtime.CodexAppServerAdapter.start(
            codex_bin="codex",
            work_dir=tmp_path,
            goal_id="loopx-manager",
            objective="global",
            runtime_profile="restricted",
            sandbox="danger-full-access",
        )

    assert started is False


@pytest.mark.parametrize("resume_thread_id", [None, "thread-loopx-chat"])
def test_explicit_manager_model_and_effort_reach_start_resume_and_turn(
    monkeypatch, tmp_path, resume_thread_id
):
    process = _FakeAppServerProcess()
    monkeypatch.setattr(chat_agent.shutil, "which", lambda _: "codex")
    monkeypatch.setattr(chat_agent.subprocess, "Popen", lambda *a, **k: process)
    session = chat_agent.CodexChatAgentSession.start(
        codex_bin="codex",
        work_dir=tmp_path,
        goal_id="loopx-manager",
        objective="global",
        model="gpt-6-astra",
        reasoning_effort="medium",
        resume_thread_id=resume_thread_id,
    )
    with closing(session):
        requests = [json.loads(line) for line in process.stdin.getvalue().splitlines()]
        start = next(
            r for r in requests if r["method"] in {"thread/start", "thread/resume"}
        )
        assert start["params"]["model"] == "gpt-6-astra"
        assert start["params"]["config"]["model_reasoning_effort"] == "medium"
        turns = []

        def request(method, params, **kwargs):
            turns.append((method, params))
            return {"turn": {"id": "fixture-turn"}}

        monkeypatch.setattr(session, "_request", request)
        monkeypatch.setattr(
            session,
            "_next_event",
            lambda **kwargs: {
                "method": "turn/completed",
                "params": {"turn": {"status": "completed"}},
            },
        )
        session.send("Which Goals?")
        assert turns[0][0] == "turn/start"
        assert turns[0][1]["model"] == "gpt-6-astra"
        assert turns[0][1]["effort"] == "medium"


@pytest.mark.parametrize("grant,sandbox", [
    ("workspace_write", "workspace-write"), ("workspace_read", "read-only"),
])
@pytest.mark.parametrize("explicit", [{}, {"model": "pinned-model"}, {"reasoning_effort": "low"}])
def test_project_resume_uses_effective_host_settings_without_widening_grant(
    monkeypatch, tmp_path, grant, sandbox, explicit
):
    from loopx.capabilities.native_chat.project_context import ChatProjectContexts

    context = ChatProjectContexts([tmp_path], workspace_grant=grant).available()[0]
    process = _FakeAppServerProcess(config_response={"config": {
        "model": "project-model", "model_reasoning_effort": "high",
        "sandbox_mode": "danger-full-access", "approval_policy": "on-request",
    }})
    real_which, real_popen = chat_agent.shutil.which, chat_agent.subprocess.Popen
    monkeypatch.setattr(chat_agent.shutil, "which", lambda binary: "codex" if binary == "codex" else real_which(binary))
    monkeypatch.setattr(chat_agent.subprocess, "Popen", lambda command, *a, **k:
        process if command[0] == "codex" else real_popen(command, *a, **k))
    session = chat_agent.CodexChatAgentSession.start(
        codex_bin="codex", work_dir=tmp_path, goal_id=None, objective="project",
        project_context=context, resume_thread_id="thread-loopx-chat", **explicit,
    )
    with closing(session):
        requests = [json.loads(line) for line in process.stdin.getvalue().splitlines()]
        assert next(r for r in requests if r.get("method") == "config/read")["params"] == {
            "cwd": str(tmp_path), "includeLayers": False,
        }
        resume = next(r for r in requests if r.get("method") == "thread/resume")["params"]
        assert not any(r.get("method") == "thread/start" for r in requests)
        assert resume["threadId"] == session.thread_id == "thread-loopx-chat"
        assert resume["model"] == explicit.get("model", "project-model")
        assert resume["config"] == {"model_reasoning_effort": explicit.get("reasoning_effort", "high")}
        assert resume["sandbox"] == sandbox and resume["approvalPolicy"] == "never"
        sent = []
        monkeypatch.setattr(session, "_request", lambda method, params, **kw: (
            sent.append((method, params)) or {"turn": {"id": "same-thread-turn"}}))
        monkeypatch.setattr(session, "_next_event", lambda **kw: {
            "method": "turn/completed", "params": {"turn": {"status": "completed"}},
        })
        session.send("Continue the project request.")
        assert sent[0][1]["model"] == resume["model"]
        assert sent[0][1]["effort"] == resume["config"]["model_reasoning_effort"]
        prompt = sent[0][1]["input"][0]["text"]
        assert ("For bounded workspace edits" in prompt) is (grant == "workspace_write")
        assert ("Do not edit files" in prompt) is (grant == "workspace_read")


@pytest.mark.parametrize("execution_mode", [False, True])
def test_focused_edit_guidance_reaches_confirmed_execution_only(tmp_path, monkeypatch, execution_mode):
    session = chat_agent.CodexChatAgentSession(
        process=SimpleNamespace(poll=lambda: None), messages=queue.Queue(),
        thread_id="focused-edit-thread", work_dir=tmp_path, execution_mode=execution_mode,
    )
    sent = []
    monkeypatch.setattr(session, "_request", lambda method, params, **kw: (
        sent.append((method, params)) or {"turn": {"id": "focused-edit-turn"}}))
    monkeypatch.setattr(session, "_next_event", lambda **kw: {
        "method": "turn/completed", "params": {"turn": {"status": "completed"}},
    })
    session.send("Repair the named files; preserve the other project files.")
    assert sent[0][0] == "turn/start" and sent[0][1]["threadId"] == session.thread_id
    prompt = sent[0][1]["input"][0]["text"]
    assert ("For bounded workspace edits" in prompt) is execution_mode
    assert ("Do not edit files" in prompt) is not execution_mode
    assert "protected_action" in prompt and "gate" in prompt
    for competing_route in (
        "For a Todo proposal include goal_id",
        "emit context_handoff={goal_id,agent_id,brief}",
        "include goal_draft={objective,completion_criteria",
    ):
        assert (competing_route in prompt) is not execution_mode
    if execution_mode:
        assert chat.WORK_RESULT_VERIFICATION_INSTRUCTION in prompt
        assert "Never claim the change has been written without a verified control-plane receipt" not in prompt
        assert "keep proposals=[], goal_draft=null and context_handoff=null" in prompt
        assert "protected_action must be null" in prompt


@pytest.mark.parametrize("mode", [
    {}, {"runtime_profile": "trusted_owner"}, {"project_work": True}, {"execution_mode": True},
])
def test_turn_guidance_scopes_gates_without_cutting_requested_results(mode):
    prompt = chat._turn_prompt(
        "Inspect the seven requested files; publishing still needs owner authorization.", **mode
    )
    assert "stop only actions that depend on the missing authority or tool" in prompt
    assert "Continue independent authorized work" in prompt
    assert "End the request only when no independent authorized work remains" in prompt
    assert "describe the unresolved gate in gate" in prompt
    assert "Preserve all requested results" in prompt
    assert "more than five actionable items" not in prompt
    # Scoped continuation cannot grant execution through the protected route.
    if mode.get("execution_mode"):
        assert "protected_action must be null" in prompt
    else:
        assert "never authority to execute" in prompt


@pytest.mark.parametrize("config", [[], {"model": 42}, {"model_reasoning_effort": {"invalid": "high"}}])
def test_invalid_effective_project_settings_close_without_replacement_thread(monkeypatch, tmp_path, config):
    from loopx.capabilities.native_chat.project_context import ChatProjectContexts

    process = _FakeAppServerProcess(config_response={"config": config})
    real_which, real_popen = chat_agent.shutil.which, chat_agent.subprocess.Popen
    monkeypatch.setattr(chat_agent.shutil, "which", lambda binary: "codex" if binary == "codex" else real_which(binary))
    monkeypatch.setattr(chat_agent.subprocess, "Popen", lambda command, *a, **k:
        process if command[0] == "codex" else real_popen(command, *a, **k))
    with pytest.raises(chat_agent.CodexChatAgentError, match="invalid project"):
        chat_agent.CodexChatAgentSession.start(
            codex_bin="codex", work_dir=tmp_path, goal_id=None, objective="project",
            project_context=ChatProjectContexts([tmp_path]).available()[0],
            resume_thread_id="thread-loopx-chat",
        )
    assert process.poll() is not None
    requests = [json.loads(line) for line in process.stdin.getvalue().splitlines()]
    assert not any(r.get("method") in {"thread/start", "thread/resume"} for r in requests)


def test_project_resume_config_read_failure_does_not_resume_or_replace(monkeypatch, tmp_path):
    from loopx.capabilities.native_chat.project_context import ChatProjectContexts

    requests = []
    original = chat_agent.CodexChatAgentSession._request

    def request(self, method, params, **kwargs):
        requests.append(method)
        if method == "config/read":
            raise self._runtime_error("Codex project configuration is unavailable.")
        return original(self, method, params, **kwargs)

    process = _FakeAppServerProcess()
    real_which, real_popen = chat_agent.shutil.which, chat_agent.subprocess.Popen
    monkeypatch.setattr(chat_agent.shutil, "which", lambda binary: "codex" if binary == "codex" else real_which(binary))
    monkeypatch.setattr(chat_agent.subprocess, "Popen", lambda command, *a, **k:
        process if command[0] == "codex" else real_popen(command, *a, **k))
    monkeypatch.setattr(chat_agent.CodexChatAgentSession, "_request", request)
    with pytest.raises(chat_agent.CodexChatAgentError, match="configuration is unavailable"):
        chat_agent.CodexChatAgentSession.start(
            codex_bin="codex", work_dir=tmp_path, goal_id=None, objective="project",
            project_context=ChatProjectContexts([tmp_path]).available()[0],
            resume_thread_id="thread-loopx-chat",
        )
    assert requests == ["initialize", "config/read"] and process.poll() is not None


@pytest.mark.parametrize("terminal_method", ["error", "turn/completed"])
@pytest.mark.parametrize(
    "info,expected",
    [
        ("cyberPolicy", "cyber_policy"),
        ("misalignmentPolicyViolation", "misalignment_policy_violation"),
        ("usageLimitExceeded", "usage_limit_exceeded"),
        ("rateLimitExceeded", "rate_limit_exceeded"),
        ("serverOverloaded", "server_overloaded"),
        ("contextWindowExceeded", "context_window_exceeded"),
        ("unauthorized", "unauthorized"),
        ({"httpConnectionFailed": {}}, "upstream_transport_failure"),
        ({"responseStreamConnectionFailed": {"httpStatusCode": 503}}, "upstream_transport_failure"),
        ({"responseStreamDisconnected": {"httpStatusCode": None}}, "upstream_transport_failure"),
        ({"responseTooManyFailedAttempts": {}}, "upstream_transport_failure"),
        ({"responseStreamDisconnected": None}, "host_gate"),
        ({"responseStreamDisconnected": {}, "httpConnectionFailed": {}}, "host_gate"),
        ({"activeTurnNotSteerable": {"turnKind": "review"}}, "host_gate"),
        ("futureVariant", "host_gate"),
        ({"unknown": "cyberPolicy"}, "host_gate"),
        (None, "host_gate"),
    ],
)
def test_typed_terminal_errors_preserve_category_without_promoting_partial_answer(
    monkeypatch,
    tmp_path,
    terminal_method,
    info,
    expected,
):
    session = chat_agent.CodexChatAgentSession(
        process=_FakeAppServerProcess(),
        messages=queue.Queue(),
        thread_id="thread-fixture",
        work_dir=tmp_path,
    )
    error = {
        "codexErrorInfo": info,
        "message": "private-fixture cyberPolicy",
        "additionalDetails": "private-fixture",
    }
    params = {"threadId": "thread-fixture", "turnId": "turn-fixture"}
    if terminal_method == "error":
        params.update(error=error, willRetry=False)
    else:
        params["turn"] = {"id": "turn-fixture", "status": "failed", "error": error}
    upstream = iter(
        [
            {
                "method": "item/agentMessage/delta",
                "params": {"delta": "Partial answer."},
            },
            {"method": terminal_method, "params": params},
        ]
    )
    monkeypatch.setattr(
        session, "_request", lambda *a, **kw: {"turn": {"id": "turn-fixture"}}
    )
    monkeypatch.setattr(session, "_next_event", lambda **kw: next(upstream))
    events = []
    with pytest.raises(chat_agent.CodexChatAgentError) as caught:
        session.send("Report progress.", on_event=lambda k, p: events.append((k, p)))
    assert caught.value.error_code == expected
    assert "private-fixture" not in str(caught.value) + json.dumps(caught.value.gate)
    assert not any(k == "answer.final" for k, _ in events)
    if expected in {"cyber_policy", "misalignment_policy_violation"}:
        assert caught.value.gate["kind"] == "policy_gate"
        assert "不会自动重放" in caught.value.gate["next_action"]


@pytest.mark.parametrize("status", [{}, {"status": 400}])
def test_structured_invalid_upstream_request_is_not_a_generic_host_gate(status) -> None:
    error = chat_agent._terminal_turn_error(
        {
            "codexErrorInfo": "other",
            "message": json.dumps(
                {
                    "type": "error",
                    **status,
                    "error": {
                        "type": "invalid_request_error",
                        "message": "private upstream model detail",
                    },
                }
            ),
        },
        "generic fallback",
    )
    assert error.error_code == "upstream_invalid_request"
    assert "private upstream" not in str(error) + json.dumps(error.gate)
    assert "模型" in error.gate["next_action"]
    assert "不会自动重放" in error.gate["next_action"]


@pytest.mark.parametrize("status", [None, True, 400.0, "400", 401, 500])
def test_conflicting_or_malformed_http_status_does_not_classify_request_error(status):
    error = chat_agent._terminal_turn_error({"codexErrorInfo": "other", "message": json.dumps({
        "status": status, "error": {"type": "invalid_request_error", "message": "private detail"},
    })}, "generic fallback")
    assert error.error_code == "host_gate"
    assert str(error) == "generic fallback"
    assert "private detail" not in json.dumps(error.gate)


@pytest.mark.parametrize("terminal_method", ["error", "turn/completed"])
def test_statusless_request_rejection_settles_without_final_answer(monkeypatch, tmp_path, terminal_method):
    session = chat_agent.CodexChatAgentSession(
        process=_FakeAppServerProcess(), messages=queue.Queue(),
        thread_id="request-fixture", work_dir=tmp_path,
    )
    error = {"codexErrorInfo": "other", "message": json.dumps({"error": {
        "type": "invalid_request_error", "message": "private provider model details",
    }})}
    params = {"threadId": "request-fixture", "turnId": "rejected-turn"}
    if terminal_method == "error":
        params.update(error=error, willRetry=False)
    else:
        params["turn"] = {"id": "rejected-turn", "status": "failed", "error": error}
    monkeypatch.setattr(session, "_request", lambda *a, **kw: {"turn": {"id": "rejected-turn"}})
    monkeypatch.setattr(session, "_next_event", lambda **kw: {"method": terminal_method, "params": params})
    events = []
    with pytest.raises(chat_agent.CodexChatAgentError) as caught:
        session.send("Answer this synthetic request.", on_event=lambda k, p: events.append((k, p)))
    assert caught.value.error_code == "upstream_invalid_request"
    assert "private provider" not in str(caught.value) + json.dumps(caught.value.gate)
    assert not any(k == "answer.final" for k, _ in events)


def test_unstructured_upstream_error_stays_generic() -> None:
    error = chat_agent._terminal_turn_error(
        {"codexErrorInfo": "other", "message": "private upstream error"},
        "generic fallback",
    )
    assert error.error_code == "host_gate"
    assert "private upstream" not in str(error) + json.dumps(error.gate)


def test_typed_bad_request_error_classifies_without_leaking_prose() -> None:
    error = chat_agent._terminal_turn_error(
        {
            "codexErrorInfo": "badRequest",
            "message": "private model entitlement detail",
        },
        "generic fallback",
    )
    assert error.error_code == "upstream_invalid_request"
    assert "private model" not in str(error) + json.dumps(error.gate)
    assert "模型" in error.gate["next_action"]
    assert "不会自动重放" in error.gate["next_action"]


@pytest.mark.parametrize("terminal_method", ["error", "turn/completed"])
def test_typed_model_not_found_names_the_cause_without_leaking_prose(monkeypatch, tmp_path, terminal_method):
    error = {"codexErrorInfo": "modelNotFound", "message":
             "The 'private-account-model' model is not supported when using Codex with a ChatGPT account."}
    classified = chat_agent._terminal_turn_error(error, "generic fallback")
    assert classified.error_code == chat_agent.UNSUPPORTED_MODEL_ERROR_CODE
    assert str(classified) == "执行器当前不支持会话所选的模型，本轮未完成。"
    assert classified.gate["kind"] == "host_tool_gate"
    assert "换一个当前账户可用的模型" in classified.gate["next_action"]
    assert "不会自动重放" in classified.gate["next_action"]
    assert "private-account-model" not in str(classified) + json.dumps(classified.gate)

    session = chat_agent.CodexChatAgentSession(
        process=_FakeAppServerProcess(), messages=queue.Queue(),
        thread_id="model-fixture", work_dir=tmp_path,
    )
    params = {"threadId": "model-fixture", "turnId": "refused-turn"}
    if terminal_method == "error":
        params.update(error=error, willRetry=False)
    else:
        params["turn"] = {"id": "refused-turn", "status": "failed", "error": error}
    monkeypatch.setattr(session, "_request", lambda *a, **kw: {"turn": {"id": "refused-turn"}})
    monkeypatch.setattr(session, "_next_event", lambda **kw: {"method": terminal_method, "params": params})
    events = []
    with pytest.raises(chat_agent.CodexChatAgentError) as caught:
        session.send("Answer this synthetic request.", on_event=lambda k, p: events.append((k, p)))
    assert caught.value.error_code == chat_agent.UNSUPPORTED_MODEL_ERROR_CODE
    assert not any(k == "answer.final" for k, _ in events)


@pytest.mark.parametrize("retry_info", [
    "rateLimitExceeded", "serverOverloaded",
    {"responseStreamConnectionFailed": {"httpStatusCode": 429}},
    {"responseStreamDisconnected": {"httpStatusCode": 503}},
])
def test_retry_and_unrelated_policy_events_do_not_terminate_current_turn(
    monkeypatch, tmp_path, retry_info
):
    session = chat_agent.CodexChatAgentSession(
        process=_FakeAppServerProcess(),
        messages=queue.Queue(),
        thread_id="thread-fixture",
        work_dir=tmp_path,
    )
    upstream = iter(
        [
            {
                "method": "error",
                "params": {
                    "threadId": "other-thread",
                    "turnId": "turn-fixture",
                    "error": {"codexErrorInfo": "cyberPolicy"},
                    "willRetry": False,
                },
            },
            {
                "method": "error",
                "params": {
                    "threadId": "thread-fixture",
                    "turnId": "other-turn",
                    "error": {"codexErrorInfo": "cyberPolicy"},
                    "willRetry": False,
                },
            },
            {
                "method": "error",
                "params": {
                    "threadId": "thread-fixture",
                    "turnId": "turn-fixture",
                    "error": {
                        "codexErrorInfo": retry_info,
                        "message": "private upstream request",
                        "additionalDetails": "private upstream detail",
                    },
                    "willRetry": True,
                },
            },
            {"method": "item/agentMessage/delta", "params": {"delta": "Recovered."}},
            {
                "method": "turn/completed",
                "params": {"turn": {"id": "turn-fixture", "status": "completed"}},
            },
        ]
    )
    monkeypatch.setattr(
        session, "_request", lambda *a, **kw: {"turn": {"id": "turn-fixture"}}
    )
    monkeypatch.setattr(session, "_next_event", lambda **kw: next(upstream))
    events = []
    result = session.send(
        "Report progress.", on_event=lambda k, p: events.append((k, p))
    )
    assert result["message"] == "Recovered."
    retry_events = [
        p for k, p in events if k == "agent.phase" and p["label"] == "Codex 正在重试"
    ]
    assert retry_events == [{
        "label": "Codex 正在重试", "method": "error",
        "retry": {"codex_error_info": retry_info},
    }]
    assert "private upstream" not in json.dumps(events)
    assert sum(k == "answer.final" for k, p in events) == 1


@pytest.mark.parametrize("variant", [
    "httpConnectionFailed", "responseStreamConnectionFailed",
    "responseStreamDisconnected", "responseTooManyFailedAttempts",
])
@pytest.mark.parametrize("status", [None, 429, 503])
def test_retry_http_diagnostics_keep_only_typed_status(variant, status):
    actual = chat_agent._retry_error_details({
        "codexErrorInfo": {variant: {
            "httpStatusCode": status, "message": "private upstream request",
        }},
        "message": "private upstream request", "additionalDetails": "private detail",
    })
    assert actual == {"retry": {"codex_error_info": {variant: {"httpStatusCode": status}}}}
    assert "private" not in json.dumps(actual)


@pytest.mark.parametrize("status", [True, False, -1, 65536, "503", 503.0, {}, []])
def test_retry_http_diagnostics_do_not_coerce_untrusted_status(status):
    assert chat_agent._retry_error_details({
        "codexErrorInfo": {"httpConnectionFailed": {"httpStatusCode": status}},
    }) == {"retry": {"codex_error_info": {"httpConnectionFailed": {}}}}


@pytest.mark.parametrize("info", [
    None, [], "private-future-error", {"private-future-error": {}},
    {"responseStreamDisconnected": None},
    {"responseStreamDisconnected": {}, "httpConnectionFailed": {}},
    {"activeTurnNotSteerable": {"turnKind": []}},
    {"activeTurnNotSteerable": {"turnKind": "private-future-kind"}},
])
def test_retry_unknown_shapes_keep_generic_phase_without_private_details(info):
    assert chat_agent._retry_error_details({
        "codexErrorInfo": info, "message": "private request", "additionalDetails": "private detail",
    }) == {}


@pytest.mark.parametrize("kind", ["review", "compact"])
def test_retry_nonsteerable_details_use_existing_provider_turn_kind(kind):
    assert chat_agent._retry_error_details({
        "codexErrorInfo": {"activeTurnNotSteerable": {"turnKind": kind, "detail": "private"}},
    }) == {"retry": {"codex_error_info": {"activeTurnNotSteerable": {"turnKind": kind}}}}


def test_native_child_callback_is_scoped_to_owned_thread_and_turn(monkeypatch, tmp_path):
    session = chat_agent.CodexChatAgentSession(process=_FakeAppServerProcess(),
        messages=queue.Queue(), thread_id="thread-fixture", work_dir=tmp_path)
    item = {"type": "collabAgentToolCall", "id": "call-1", "tool": "spawnAgent"}
    events = iter([
        {"method": "item/completed", "params": {"threadId": "other", "turnId": "turn-fixture", "item": item}},
        {"method": "item/completed", "params": {"threadId": "thread-fixture", "turnId": "old-turn", "item": item}},
        {"method": "item/completed", "params": {"threadId": "thread-fixture", "turnId": "turn-fixture", "item": item}},
        {"method": "item/agentMessage/delta", "params": {"delta": "Ready."}},
        {"method": "turn/completed", "params": {"turn": {"status": "completed"}}},
    ])
    monkeypatch.setattr(session, "_request", lambda *a, **kw: {"turn": {"id": "turn-fixture"}})
    monkeypatch.setattr(session, "_next_event", lambda **kw: next(events))
    observed = []
    session.send("Reply briefly.", on_native_item=observed.append)
    assert observed == [item]


def test_turn_retry_keeps_the_adapter_selected_before_failed_start(tmp_path, monkeypatch):
    import runpy
    from concurrent.futures import ThreadPoolExecutor

    from loopx.chat.store import ChatSessionStore

    native_calls = tmp_path / "native-calls.jsonl"
    fixture = Path(__file__).resolve().parents[1] / "examples" / "loopx-chat-runtime-smoke.py"
    source = runpy.run_path(str(fixture))["FAKE_CODEX"]
    source = source.replace(
        '    method = request.get("method")',
        '    method = request.get("method")\n'
        f"    with open({str(native_calls)!r}, 'a') as log:\n"
        '        print(json.dumps(method), file=log)\n',
        1,
    )
    executable = tmp_path / "codex"
    executable.write_text(source, encoding="utf-8")
    executable.chmod(0o700)
    store = ChatSessionStore(tmp_path / "runtime")
    runtime = chat_runtime.ChatRuntimeController(store=store, codex_bin=str(executable))
    home = tmp_path / "codex-home"
    home.mkdir()
    runtime.codex_home = home
    first_starting = threading.Event()
    retry_selected_adapter = threading.Event()
    first_returned = threading.Event()
    with closing(runtime):
        session, _ = runtime.open_session(
            goal_id="fixture", agent_id="codex", work_dir=tmp_path,
            objective="Keep this native conversation.", mode="new",
        )
        session_id = session["session_id"]
        adapter = runtime.adapters[session_id]
        start_worker = runtime._start_accepted_turn_worker
        start_thread = threading.Thread.start

        def hold_retry_before_worker_registration(**kwargs):
            if first_starting.is_set():
                assert kwargs["adapter"] is adapter
                retry_selected_adapter.set()
                assert first_returned.wait(timeout=5)
            return start_worker(**kwargs)

        def fail_first_worker(thread):
            if getattr(thread, "_target", None) == runtime._run_turn and not first_starting.is_set():
                first_starting.set()
                assert retry_selected_adapter.wait(timeout=5)
                raise RuntimeError("can't start new thread")
            start_thread(thread)

        monkeypatch.setattr(runtime, "_start_accepted_turn_worker", hold_retry_before_worker_registration)
        monkeypatch.setattr(threading.Thread, "start", fail_first_worker)

        def submit():
            return runtime.submit_turn(
                session_id=session_id, client_turn_id="same-turn", message="complete normally",
                work_dir=tmp_path, objective="Keep this native conversation.",
            )

        def submit_first():
            try:
                return submit()
            finally:
                first_returned.set()

        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(submit_first)
            assert first_starting.wait(timeout=5)
            retry = executor.submit(submit)
            with pytest.raises(RuntimeError, match="can't start new thread"):
                first.result(timeout=7)
            replay, created = retry.result(timeout=7)

        assert created is False
        completed = runtime.wait_for_turn(session_id=session_id, turn_id=replay["turn_id"], timeout_sec=8)
        assert completed["status"] == "completed", completed.get("error")
        assert completed["upstream_turn_id"] == "durable-turn-1"
        assert runtime.adapters[session_id] is adapter
        assert adapter.healthcheck()
        assert store.load_session(session_id)["upstream_thread_id"] == "durable-thread"
        assert [json.loads(line) for line in native_calls.read_text().splitlines()].count("turn/start") == 1
        assert runtime.close_session(session_id) is True
        assert not adapter.healthcheck()
