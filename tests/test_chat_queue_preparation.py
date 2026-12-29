"""Accepted requests must settle even when the runtime cannot be prepared."""

import json
from pathlib import Path
import runpy
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

import pytest

from loopx.chat import CHAT_RESPONSE_EXAMPLE_SUFFIX
from loopx.chat.agent import CodexChatAgentError
from loopx.chat.coordination import PROJECT_CONTEXT_VERSION
from loopx.chat.runtime import ChatRuntimeController, CodexAppServerAdapter
from loopx.chat.server import ChatHTTPServer, ChatRequestHandler
from loopx.chat.store import ChatSessionStore
from loopx.extensions.lark.goal_topic_runtime import (
    LarkGoalTopicTurnFailed, answer_lark_goal_topic,
)
from loopx.extensions.lark.manager_context import manager_failure_reply

# Bound deliberate RPC silence, while allowing a loaded worker to launch Python.
STARTUP_TIMEOUT_SECONDS = 3.0


def session_runtime(tmp_path, *, channel="goal.public-research"):
    store = ChatSessionStore(tmp_path)
    session = store.create_session(
        goal_id="public-research", agent_id="codex", channel_id=channel,
        executor_endpoint_id="codex", adapter_kind="codex_app_server",
        upstream_thread_id="public-thread", upstream_mode="chat",
    )
    return store, str(session["session_id"]), ChatRuntimeController(
        store=store, codex_bin="unused-test-codex",
    )


@pytest.mark.parametrize("document", [False, True])
def test_restarted_queue_delivers_original_material_to_native_turn(tmp_path, monkeypatch, document):
    import queue
    from types import SimpleNamespace
    from loopx.chat.agent import CodexChatAgentSession

    store, sid, _ = session_runtime(tmp_path)
    material = "Explain this exact source:\n```python\nif ready:\n    print('a  b')\n```\n\n原文：a\u00a0b"
    import base64
    raw = material.encode("utf-8")
    attachments = [{"id": "source", "name": "source.txt", "mime_type": "text/plain", "size": len(raw),
                    "data_url": "data:text/plain;base64," + base64.b64encode(raw).decode()}] if document else []
    original, _ = store.create_queued_turn(
        sid, client_turn_id="material-request", message=material, attachments=attachments, origin="web")
    store = ChatSessionStore(tmp_path)
    runtime = ChatRuntimeController(store=store, codex_bin="unused-test-codex")
    native = CodexChatAgentSession(process=SimpleNamespace(poll=lambda: None),
        messages=queue.Queue(), thread_id="public-thread", work_dir=tmp_path)
    sent = []

    def write(packet):
        assert packet["method"] == "turn/start"
        sent.append(packet["params"])
        native.messages.put({"id": packet["id"], "result": {"turn": {"id": "native-material"}}})
        native.messages.put({"method": "item/completed", "params": {"item": {
            "type": "agentMessage", "phase": "final_answer", "text": "Received the source."}}})
        native.messages.put({"method": "turn/completed", "params": {"turn": {"status": "completed"}}})

    monkeypatch.setattr(native, "_write", write)
    monkeypatch.setattr(runtime, "_ensure_adapter", lambda *a, **kw: CodexAppServerAdapter(native))
    runtime.resume_session_queue(session_id=sid, work_dir=tmp_path, objective="Explain source")
    result = runtime.wait_for_turn(session_id=sid, turn_id=original["turn_id"], timeout_sec=10)
    runtime.close()
    assert result["status"] == "completed"
    assert len(sent) == 1 and sent[0]["threadId"] == "public-thread"
    assert sent[0]["input"][0]["text"].endswith(material + CHAT_RESPONSE_EXAMPLE_SUFFIX)
    assert store.turn_for_client(sid, "material-request")["message"] == material
    assert store.messages(sid)[0]["text"] == material
    if document:
        assert sent[0]["input"][-1] == {"type": "text", "text": material}
        assert store.messages(sid)[0]["attachments"] == attachments


def test_live_queue_recovers_reserved_answer_then_runs_followup(tmp_path, monkeypatch, caplog):
    import errno
    import queue
    from types import SimpleNamespace
    from loopx.chat.agent import CodexChatAgentSession

    store, sid, runtime = session_runtime(tmp_path)
    original, _ = store.create_queued_turn(sid, client_turn_id="first", message="First request.")
    followup, _ = store.create_queued_turn(sid, client_turn_id="second", message="Follow-up request.")
    native = CodexChatAgentSession(process=SimpleNamespace(poll=lambda: None),
        messages=queue.Queue(), thread_id="public-thread", work_dir=tmp_path)
    sent = []

    def write(packet):
        assert packet["method"] == "turn/start"
        sent.append(packet["params"]["input"][0]["text"])
        text = f"Answer {len(sent)}."
        native.messages.put({"id": packet["id"], "result": {"turn": {"id": f"native-{len(sent)}"}}})
        native.messages.put({"method": "item/completed", "params": {"item": {
            "type": "agentMessage", "phase": "final_answer", "text": text}}})
        native.messages.put({"method": "turn/completed", "params": {"turn": {"status": "completed"}}})

    publish = store.finalize_managed_turn_completion
    failures = []

    def fail_first_publication(session_id, turn_id, **kwargs):
        if turn_id == original["turn_id"] and not failures:
            failures.append(turn_id)
            raise OSError(errno.EIO, "PRIVATE_ERROR_DETAIL")
        return publish(session_id, turn_id, **kwargs)

    monkeypatch.setattr(native, "_write", write)
    monkeypatch.setattr(runtime, "_ensure_adapter", lambda *a, **kw: CodexAppServerAdapter(native))
    monkeypatch.setattr(store, "finalize_managed_turn_completion", fail_first_publication)
    runtime.resume_session_queue(session_id=sid, work_dir=tmp_path, objective="Answer requests")
    try:
        assert runtime.wait_for_turn(session_id=sid, turn_id=followup["turn_id"], timeout_sec=10)["status"] == "completed"
        first = store.load_turn(sid, original["turn_id"])
        assert first["status"] == "completed" and first["response"]["message"] == "Answer 1."
        assert failures == [original["turn_id"]]
        assert len(sent) == 2 and "First request." in sent[0] and "Follow-up request." in sent[1]
        assert [m["text"] for m in store.messages(sid) if m["role"] == "agent"] == ["Answer 1.", "Answer 2."]
        events = store.events_after(sid, original["turn_id"], None)
        assert [e["kind"] for e in events if e["kind"] in {"turn.completed", "turn.failed"}] == ["turn.completed"]
        assert f"turn={original['turn_id']} phase=publish_saved_answer errno={errno.EIO}" in caplog.text
        assert "PRIVATE_ERROR_DETAIL" not in caplog.text
    finally:
        runtime.close()


def _prepared_acceptance(store, sid, display, boundary):
    """Reopen a persisted prefix of the TS acceptance transaction.

    The Python message/event writers no longer participate in this transaction.
    Use the real accepted ids, frame and planner digest at each write boundary.
    """
    from loopx.control_plane.chat_turn_acceptance import (
        CHAT_TURN_ACCEPTANCE_CAPSULE_SCHEMA, plan_managed_turn_acceptance,
    )

    session_path = store._session_path(sid)
    original = session_path.read_bytes()
    turn, _ = store.create_turn(sid, client_turn_id="original", message="Execution request",
                                display_message=display, origin="web")
    tid = turn["turn_id"]
    plan = plan_managed_turn_acceptance(
        session_id=sid, client_turn_id="original", message=turn["message"], display_message=display,
        attachments=[], origin="web", loopx_execution=False, loopx_request=None,
        candidate_turn_id=tid, candidate_message_id=store.messages(sid)[0]["message_id"],
        accepted_at=turn["created_at"], session=json.loads(original), active_turn=None,
        matching_turn=None, turns=[], messages=[], queued_events=[])
    turn["_acceptance"] = dict(schema_version=CHAT_TURN_ACCEPTANCE_CAPSULE_SCHEMA, phase="prepared",
                               request_sha256=plan.request_sha256, message_id=plan.message_id,
                               display_message=display, attachments=[])
    store._turn_path(sid, tid).write_text(json.dumps(turn))
    if boundary != "before_clear":
        store._event_path(sid, tid).unlink()
    if boundary in {"before_message", "before_activation"}:
        (session_path.parent / "messages.jsonl").unlink()
    if boundary == "before_activation":
        session_path.write_bytes(original)


@pytest.mark.parametrize("failure", ["before_message", "before_event", "before_clear"])
@pytest.mark.parametrize("display", ["Execution request", "Original visible request 原文"])
def test_queue_replay_leaves_prepared_managed_input_with_its_owner(tmp_path, failure, display):
    """A queue-mode retry cannot replace the managed owner's display or identity."""
    store, sid, _ = session_runtime(tmp_path)
    _prepared_acceptance(store, sid, display, failure)
    prepared = store.turn_for_client(sid, "original")
    assert prepared and "_acceptance" in prepared
    # Reopen after the crash; the durable capsule belongs to managed acceptance.
    restarted = ChatSessionStore(tmp_path)
    before_messages = restarted.messages(sid)
    before_events = restarted.events_after(sid, prepared["turn_id"], None)
    replay, created = restarted.create_queued_turn(
        sid, client_turn_id="original", message="Execution request", origin="web")
    assert not created and replay == prepared
    assert restarted.messages(sid) == before_messages
    assert restarted.events_after(sid, prepared["turn_id"], None) == before_events
    accepted = restarted.accept_managed_turn(sid, client_turn_id="original", message="Execution request",
                                             display_message=display, origin="web")
    assert accepted.turn["turn_id"] == prepared["turn_id"] and "_acceptance" not in accepted.turn
    assert accepted.dispatch_required
    inputs = restarted.messages(sid)
    assert len(inputs) == 1 and inputs[0]["text"] == display
    assert inputs[0]["message_id"] == prepared["_acceptance"]["message_id"]


def test_queue_claim_cannot_dispatch_prepared_managed_acceptance(tmp_path):
    """A crash before activation still requires the original acceptance owner."""
    store, sid, _ = session_runtime(tmp_path)
    _prepared_acceptance(store, sid, "Original visible request", "before_activation")
    prepared = store.turn_for_client(sid, "original")
    restarted = ChatSessionStore(tmp_path)
    assert restarted.load_session(sid)["active_turn_id"] is None
    with pytest.raises(ValueError, match="managed.*acceptance"):
        restarted.claim_next_queued_turn(sid, host_claim_id="queue-host")
    assert restarted.turn_for_client(sid, "original") == prepared
    assert restarted.messages(sid) == []
    assert restarted.events_after(sid, prepared["turn_id"], None) == []
    assert restarted.load_session(sid)["active_turn_id"] is None
    accepted = restarted.accept_managed_turn(sid, client_turn_id="original", message="Execution request",
                                             display_message="Original visible request", origin="web")
    assert accepted.dispatch_required and accepted.turn["turn_id"] == prepared["turn_id"]
    assert restarted.messages(sid)[0]["text"] == "Original visible request"


@pytest.mark.parametrize("failure", ["before_message", "after_message", "before_event", "after_event"])
@pytest.mark.parametrize("recovery", ["retry", "claim"])
def test_queued_input_publication_recovers_after_restart(tmp_path, failure, recovery):
    """A durable queue entry must supply its original input exactly once."""
    store, sid, _ = session_runtime(tmp_path)
    message = "Keep the complete request: 原文\nsecond line"
    attachments = [{"id": "fixture", "name": "pixel.png", "data_url":
        "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+a1ioAAAAASUVORK5CYII="}]
    original, _ = store.create_queued_turn(
        sid, client_turn_id="original", message=message, origin="external", attachments=attachments
    )
    assert original["status"] == "queued"
    assert store.messages(sid) == []
    # Reconstruct each durable post-crash disk boundary directly (since queue
    # persistence runs in TypeScript): missing turn.queued event, pre-landed
    # queue.<tid> row before claim, or clean deferred queued state.
    if failure == "before_event":
        store._event_path(sid, original["turn_id"]).unlink()
    elif failure == "after_message":
        store.append_message(
            sid,
            message_id=f"queue.{original['turn_id']}",
            role="user",
            turn_id=original["turn_id"],
            text=message,
            origin="external",
            attachments=original["attachments"],
        )

    # Reopen the real store, discarding any process-local event buffer/locks.
    restarted = ChatSessionStore(tmp_path)
    if recovery == "retry":
        for _ in range(2):
            replay, created = restarted.create_queued_turn(
                sid, client_turn_id="original", message=message, origin="external", attachments=attachments)
            assert not created and replay == original
        claimed = restarted.claim_next_queued_turn(sid, host_claim_id="original-host")
    else:
        claimed = restarted.claim_next_queued_turn(sid, host_claim_id="original-host")
    assert claimed["turn_id"] == original["turn_id"]
    assert restarted.load_session(sid)["upstream_thread_id"] == "public-thread"
    assert [row["turn_id"] for row in restarted.queued_turns(sid)] == []
    inputs = [row for row in restarted.messages(sid) if row["role"] == "user"]
    assert len(inputs) == 1
    assert (inputs[0]["turn_id"], inputs[0]["text"], inputs[0]["origin"]) == (
        original["turn_id"], message, "external")
    assert inputs[0]["attachments"] == original["attachments"]
    events = restarted.events_after(sid, original["turn_id"], None)
    assert sum(row["kind"] == "turn.queued" for row in events) == 1
    assert restarted.claim_next_queued_turn(sid, host_claim_id="original-host") == claimed


def test_queued_input_recovery_refuses_changed_retry_before_repair(tmp_path):
    store, sid, _ = session_runtime(tmp_path)
    original, _ = store.create_queued_turn(sid, client_turn_id="original", message="Original", origin="external")
    # Simulate crash after writing turn.json before turn.queued landed.
    store._event_path(sid, original["turn_id"]).unlink()
    restarted = ChatSessionStore(tmp_path)
    for change in [{"message": "Changed"}, {"origin": "web"}]:
        with pytest.raises(ValueError, match="different request"):
            restarted.create_queued_turn(sid, **{"client_turn_id": "original", "message": "Original",
                                                "origin": "external", **change})
        assert restarted.messages(sid) == []
        assert restarted.turn_for_client(sid, "original") == original
        assert restarted.load_session(sid)["active_turn_id"] is None


def test_queued_input_recovery_rejects_conflicting_transcript_before_claim(tmp_path):
    from loopx.chat import ChatMessagePayloadConflictError

    store, sid, _ = session_runtime(tmp_path)
    original, _ = store.create_queued_turn(sid, client_turn_id="original", message="Original", origin="external")
    store._event_path(sid, original["turn_id"]).unlink()
    store.append_message(sid, role="user", text="Conflicting input", turn_id=original["turn_id"], origin="external")
    restarted = ChatSessionStore(tmp_path)
    before = restarted.messages(sid)
    with pytest.raises(ChatMessagePayloadConflictError):
        restarted.claim_next_queued_turn(sid, host_claim_id="original-host")
    assert restarted.messages(sid) == before
    assert restarted.turn_for_client(sid, "original") == original
    assert restarted.load_session(sid)["active_turn_id"] is None


@pytest.mark.parametrize("lane", ["message", "event"])
def test_queued_input_recovery_keeps_unreadable_publication_unresolved(tmp_path, lane):
    store, sid, _ = session_runtime(tmp_path)
    original, _ = store.create_queued_turn(sid, client_turn_id="original", message="Original", origin="external")
    if lane == "message":
        store._event_path(sid, original["turn_id"]).unlink()
    path = (store.root / "sessions" / sid / "messages.jsonl" if lane == "message"
            else store._event_path(sid, original["turn_id"]))
    path.write_text('{"incomplete":')
    restarted = ChatSessionStore(tmp_path)
    with pytest.raises(ValueError):
        restarted.claim_next_queued_turn(sid, host_claim_id="original-host")
    assert path.read_text() == '{"incomplete":'
    assert restarted.turn_for_client(sid, "original") == original
    assert restarted.load_session(sid)["active_turn_id"] is None


def test_queued_input_replay_does_not_reinterpret_later_execution_events(tmp_path):
    store, sid, _ = session_runtime(tmp_path)
    original, _ = store.create_queued_turn(sid, client_turn_id="original", message="Original", origin="external")
    inputs = store.messages(sid)
    path = store._event_path(sid, original["turn_id"])
    # Input publication completed before this unrelated interrupted output.
    with path.open("ab") as stream:
        stream.write(b'{"partial_execution_event":')
    events = path.read_bytes()
    replay, created = ChatSessionStore(tmp_path).create_queued_turn(
        sid, client_turn_id="original", message="Original", origin="external")
    assert not created and replay == original
    assert store.messages(sid) == inputs and path.read_bytes() == events


def test_queue_claim_cannot_overtake_input_publication(tmp_path):
    import subprocess

    store, sid, _ = session_runtime(tmp_path)
    turn, was_created = store.create_queued_turn(
        sid, client_turn_id="original", message="Original", origin="external"
    )
    assert was_created
    turn_id = turn["turn_id"]
    # Hold the exact cross-runtime Turn lock file that claimNextQueuedTurn takes
    # before appending to messages.jsonl; a second process must block until release.
    child = None
    with store._locked_turn_path(sid, turn_id, "hold_publication"):
        script = '''import json,sys
from pathlib import Path
from loopx.chat.store import ChatSessionStore
store=ChatSessionStore(Path(sys.argv[1])); sid=sys.argv[2]
print("claiming",flush=True)
turn=store.claim_next_queued_turn(sid,host_claim_id="original-host")
inputs=[row for row in store.messages(sid) if row["turn_id"]==turn["turn_id"] and row["role"]=="user"]
assert len(inputs)==1 and inputs[0]["text"]=="Original", inputs
print(json.dumps({"turn_id":turn["turn_id"]}),flush=True)
'''
        child = subprocess.Popen([sys.executable, "-c", script, str(tmp_path), sid], cwd=tmp_path,
                                 stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            assert child.stdout.readline().strip() == "claiming"
            with pytest.raises(subprocess.TimeoutExpired):
                child.wait(timeout=.2)
        except BaseException:
            child.kill()
            child.communicate(timeout=5)
            raise
    assert child is not None
    output, errors = child.communicate(timeout=10)
    assert child.returncode == 0, errors
    assert json.loads(output)["turn_id"] == turn_id
    assert [row["text"] for row in store.messages(sid) if row["role"] == "user"] == ["Original"]


def drain(runtime, session_id, tmp_path):
    runtime.resume_session_queue(session_id=session_id, work_dir=tmp_path, objective="Research")
    # A worker that already retired has completed its queue cleanup.
    with runtime.lock:
        worker = runtime.session_queue_threads.get(session_id)
    if worker:
        worker.join(3)
        assert not worker.is_alive()


@pytest.fixture
def codex_startup(tmp_path, monkeypatch):
    """Exercise the real stdio handshake and cleanup, without model execution."""
    capture = tmp_path / "requests.jsonl"
    attempts = tmp_path / "attempts"
    entered, release = tmp_path / "entered", tmp_path / "release"
    source = runpy.run_path(str(Path(__file__).parents[1] / "examples/loopx-chat-runtime-smoke.py"))["FAKE_CODEX"]
    native_processes = []
    popen = subprocess.Popen

    def start_process(command, *args, **kwargs):
        owned = isinstance(command, list) and command and command[0] == str(tmp_path / "codex")
        if owned and native_processes:
            # Check the actual owned handle before another process starts.
            # The child must not infer cleanup from a potentially reused PID.
            assert native_processes[-1].returncode is not None, "previous startup process must exit and be reaped before retry"
        process = popen(command, *args, **kwargs)
        if owned:
            native_processes.append(process)
        return process

    monkeypatch.setattr(subprocess, "Popen", start_process)

    def start(mode, *, stage="thread/resume", timeout=STARTUP_TIMEOUT_SECONDS):
        script = source.replace("#!/usr/bin/env python3", f"#!{sys.executable}")
        script = script.replace("import time", f'''import time
import os
from pathlib import Path
attempts = Path({str(attempts)!r})
previous = json.loads(attempts.read_text()) if attempts.exists() else []
attempt = len(previous) + 1
attempts.write_text(json.dumps([*previous, os.getpid()]))''')
        script = script.replace('    method = request.get("method")', f'''
    with open({str(capture)!r}, "a") as output:
        output.write(json.dumps({{"attempt": attempt, **request}}) + "\\n")
    method = request.get("method")
    if method == {stage!r}:
        if {mode!r} == "always" or (attempt == 1 and {mode!r} in {{"once", "stop"}}):
            continue
        if {mode!r} == "gate":
            print(json.dumps({{"id": request["id"], "error": {{"code": -32000, "message": "permission denied"}}}}), flush=True)
            continue
        if {mode!r} == "approval":
            print(json.dumps({{"id": 99, "method": "item/commandExecution/requestApproval", "params": {{}}}}), flush=True)
            continue
        if {mode!r} == "stop" and attempt == 2:
            Path({str(entered)!r}).touch()
            while not Path({str(release)!r}).exists():
                time.sleep(0.01)
    if method == "turn/start" and {mode!r} == "turn_timeout":
        continue''')
        fake = tmp_path / "codex"
        fake.write_text(script)
        fake.chmod(0o700)
        store, sid, _ = session_runtime(tmp_path)
        store.update_session(sid, upstream_thread_id="durable-thread",
                             coordination_context_version=PROJECT_CONTEXT_VERSION)
        runtime = ChatRuntimeController(store=store, codex_bin=str(fake), startup_timeout_sec=timeout)
        runtimes.append(runtime)
        return store, sid, runtime

    runtimes = []
    yield start, capture, attempts, entered, release
    release.touch()
    for runtime in runtimes:
        runtime.close()


@pytest.mark.parametrize("stage", ["initialize", "thread/resume"])
def test_resumed_startup_timeout_recovers_original_queued_request(codex_startup, tmp_path, stage):
    start, capture, attempts, _, _ = codex_startup
    store, sid, runtime = start("once", stage=stage)
    turn, _ = runtime.enqueue_turn(session_id=sid, client_turn_id="original", message="Research",
                                   work_dir=tmp_path, objective="Research")
    result = runtime.wait_for_turn(session_id=sid, turn_id=turn["turn_id"], timeout_sec=15)
    assert result["status"] == "completed", result
    assert store.load_session(sid)["upstream_thread_id"] == "durable-thread"
    assert store.load_session(sid)["active_turn_id"] is None
    assert len(json.loads(attempts.read_text())) == 2
    requests = [json.loads(line) for line in capture.read_text().splitlines()]
    resumes = [row for row in requests if row["method"] == "thread/resume"]
    assert all(row["params"]["threadId"] == "durable-thread" for row in resumes)
    assert all(row["params"]["approvalPolicy"] == "never" and row["params"]["sandbox"] == "read-only" for row in resumes)
    if stage == "thread/resume":
        assert len(resumes) == 2 and resumes[0]["params"] == resumes[1]["params"]
    assert not any(row["method"] == "thread/start" for row in requests)
    assert len([row for row in requests if row["method"] == "turn/start"]) == 1
    replay, created = runtime.enqueue_turn(session_id=sid, client_turn_id="original", message="Research",
                                          work_dir=tmp_path, objective="Research")
    assert not created and replay["turn_id"] == turn["turn_id"] and replay["status"] == "completed"


@pytest.mark.parametrize("mode,resumed,stage,launches", [
    ("always", True, "thread/resume", 2),
    ("gate", True, "thread/resume", 1),
    ("approval", True, "thread/resume", 1),
    ("always", False, "thread/start", 1),
    ("turn_timeout", True, "thread/resume", 1),
])
def test_startup_recovery_does_not_replay_gate_fresh_or_started_requests(
    codex_startup, tmp_path, mode, resumed, stage, launches,
):
    start, capture, attempts, _, _ = codex_startup
    _, _, runtime = start(mode, stage=stage)
    adapter = None
    try:
        with pytest.raises(CodexChatAgentError):
            adapter = CodexAppServerAdapter.start(
                codex_bin=runtime.codex_bin, work_dir=tmp_path, goal_id="public-research",
                objective="Research", resume_thread_id="durable-thread" if resumed else None,
                startup_timeout_sec=STARTUP_TIMEOUT_SECONDS,
            )
            adapter.start_turn("Research", lambda *args: None)
    finally:
        if adapter:
            adapter.close_session()
    assert len(json.loads(attempts.read_text())) == launches
    requests = [json.loads(line) for line in capture.read_text().splitlines()]
    assert len([row for row in requests if row["method"] == "turn/start"]) == (1 if mode == "turn_timeout" else 0)


def test_stop_during_silent_resume_without_startup_limit(codex_startup, tmp_path, monkeypatch):
    start, capture, attempts, _, _ = codex_startup
    store, sid, runtime = start("always", timeout=None)
    turn, _ = runtime.enqueue_turn(session_id=sid, client_turn_id="stop", message="Research",
                                   work_dir=tmp_path, objective="Research")
    limit = time.monotonic() + 15
    while not capture.exists() or "thread/resume" not in capture.read_text():
        assert time.monotonic() < limit
        time.sleep(0.02)
    # Let the queue re-read the persisted stop before the caller returns from the store.
    begin = store.begin_turn_interrupt
    check = runtime._has_live_turn_worker
    observed = threading.Event()

    def observe(session, active):
        live = check(session, active)
        if active and active["status"] == "interrupting" and not live:
            observed.set()
        return live

    def pause_after_stop(*args, **kwargs):
        result = begin(*args, **kwargs)
        assert observed.wait(5)
        return result

    monkeypatch.setattr(runtime, "_has_live_turn_worker", observe)
    monkeypatch.setattr(store, "begin_turn_interrupt", pause_after_stop)
    stopped = runtime.interrupt_turn(session_id=sid, turn_id=turn["turn_id"])
    assert stopped["status"] == "interrupted", stopped.get("error_code")
    drain(runtime, sid, tmp_path)
    assert store.load_turn(sid, turn["turn_id"])["status"] == "interrupted"
    assert len(json.loads(attempts.read_text())) == 1
    assert "turn/start" not in capture.read_text()


def test_persisted_stop_wins_after_resumed_startup_retry(codex_startup, tmp_path):
    start, capture, _, entered, release = codex_startup
    store, sid, runtime = start("stop")
    turn, _ = runtime.enqueue_turn(session_id=sid, client_turn_id="stop", message="Research",
                                   work_dir=tmp_path, objective="Research")
    deadline = time.monotonic() + 10
    while not entered.exists() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert entered.exists(), "second startup was not reached"
    # Another controller's stop receipt must survive this worker's local locks.
    stopper = ChatRuntimeController(store=store, codex_bin="unused-test-codex")
    assert stopper.interrupt_turn(session_id=sid, turn_id=turn["turn_id"])["status"] == "interrupted"
    release.touch()
    drain(runtime, sid, tmp_path)
    assert store.load_turn(sid, turn["turn_id"])["status"] == "interrupted"
    assert not any(json.loads(line)["method"] == "turn/start" for line in capture.read_text().splitlines())
    assert not any(row["kind"] == "turn.failed" for row in store.events_after(sid, turn["turn_id"], None))


@pytest.mark.parametrize("claimed", [False, True])
def test_missing_runtime_asset_settles_accepted_work_without_dispatch(
    tmp_path, monkeypatch, claimed,
):
    store, sid, runtime = session_runtime(tmp_path)
    turns = [store.create_queued_turn(sid, client_turn_id=f"request-{i}", message="Research cash flow")[0]
             for i in range(2)]
    if claimed:
        assert store.claim_next_queued_turn(sid)

    def missing_asset(*args, **kwargs):
        (tmp_path / "removed-release" / "SKILL.md").read_text()

    monkeypatch.setattr(runtime, "_ensure_adapter", missing_asset)
    drain(runtime, sid, tmp_path)
    for turn in turns:
        result = runtime.wait_for_turn(session_id=sid, turn_id=turn["turn_id"], timeout_sec=0.1)
        assert result["status"] == "failed"
        assert result["error_code"] == "runtime_unavailable"
        assert result.get("started_at") is None
        assert result.get("upstream_turn_id") is None
        assert str(tmp_path) not in result["error"]
        events = store.events_after(sid, turn["turn_id"], None)
        assert [e["kind"] for e in events].count("turn.failed") == 1
    assert not store.queued_turns(sid)
    assert store.load_session(sid)["active_turn_id"] is None

    class Adapter:
        upstream_thread_id = "public-thread"
        messages = []

        def healthcheck(self):
            return True

        def start_turn(self, message, sink):
            self.messages.append(message)
            return {"message": "Recovered"}

    adapter = Adapter()
    monkeypatch.setattr(runtime, "_ensure_adapter", lambda *a, **kw: adapter)
    retry, created = runtime.enqueue_turn(
        session_id=sid, client_turn_id="request-0", message="Research cash flow",
        work_dir=tmp_path, objective="Research",
    )
    assert not created
    assert retry["status"] == "failed"
    new, _ = runtime.enqueue_turn(
        session_id=sid, client_turn_id="explicit-new-request", message="New request",
        work_dir=tmp_path, objective="Research",
    )
    assert runtime.wait_for_turn(session_id=sid, turn_id=new["turn_id"], timeout_sec=3)["status"] == "completed"
    assert adapter.messages == ["New request"]


def test_stop_wins_over_late_preparation_failure(tmp_path, monkeypatch):
    store, sid, runtime = session_runtime(tmp_path)
    entered, release = threading.Event(), threading.Event()

    def preparation(*args, **kwargs):
        entered.set()
        assert release.wait(3)
        raise OSError("runtime removed")

    monkeypatch.setattr(runtime, "_ensure_adapter", preparation)
    turn, _ = runtime.enqueue_turn(
        session_id=sid, client_turn_id="stop-race", message="Research",
        work_dir=tmp_path, objective="Research",
    )
    assert entered.wait(3)
    assert runtime.interrupt_turn(session_id=sid, turn_id=turn["turn_id"])["status"] == "interrupted"
    release.set()
    drain(runtime, sid, tmp_path)
    assert store.load_turn(sid, turn["turn_id"])["status"] == "interrupted"
    assert not any(e["kind"] == "turn.failed" for e in store.events_after(sid, turn["turn_id"], None))


@pytest.mark.parametrize("delay_stage", ["context", "provider"])
def test_http_stop_retains_fence_until_late_worker_acknowledges(tmp_path, monkeypatch, delay_stage):
    """A failed stop retains authority; retry settles only after the worker exits."""
    import loopx.chat.coordination as coordination
    from loopx.capabilities import manager_context

    store, sid, runtime = session_runtime(tmp_path)
    entered, release = threading.Event(), threading.Event()
    dispatches, handoffs = [], []

    class Adapter:
        upstream_thread_id = "public-thread"

        def healthcheck(self):
            return True

        def close_session(self):
            pass

        def interrupt_turn(self, *args):
            pass  # Simulate an upstream read that outlives the bounded stop wait.

        def start_turn(self, message, sink):
            dispatches.append(message)
            if delay_stage == "provider" and "Old request" in message:
                entered.set()
                assert release.wait(15)
                return {"message": "Late response", "context_handoff": {"goal_id": "public-research", "agent_id": "worker"}}
            return {"message": "Fresh result"}

    def context(controller, adapter, session, turn_id, sink, **kwargs):
        if delay_stage == "context" and store.load_turn(sid, turn_id)["message"] == "Old request":
            entered.set()
            assert release.wait(15)
        return adapter, {"scope": "owner_goal"}

    monkeypatch.setattr(runtime, "_start_adapter", lambda **kw: Adapter())
    monkeypatch.setattr(coordination, "prepare_turn_context", context)
    monkeypatch.setattr(manager_context, "deliver", lambda *a, **kw: handoffs.append(kw) or {})
    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.runtime_controller, server.chat_store, server.verbose = runtime, store, False
    server_thread = threading.Thread(target=server.serve_forever, daemon=True)
    server_thread.start()
    try:
        old, _ = runtime.submit_turn(session_id=sid, client_turn_id="old-request", message="Old request", work_dir=tmp_path, objective="Research")
        tid = old["turn_id"]
        assert entered.wait(3)
        with runtime.lock:
            old_worker_done = runtime.turn_done_events[(sid, tid)]
        request = urllib.request.Request(
            f"http://127.0.0.1:{server.server_port}/api/chat/sessions/{sid}/turns/{tid}/interrupt",
            data=b"{}", headers={"Content-Type": "application/json"}, method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as rejected:
            urllib.request.urlopen(request, timeout=10)
        assert rejected.value.code == 424
        rejected.value.close()
        assert not old_worker_done.is_set(), "the late worker must still be blocked"
        assert (sid, tid) in runtime.cancelled_turns
        assert store.load_turn(sid, tid)["status"] == "interrupting"
        assert store.load_session(sid)["active_turn_id"] == tid
        assert not any(e["kind"] == "turn.interrupted" for e in store.events_after(sid, tid, None))
        replay, created = runtime.submit_turn(session_id=sid, client_turn_id="old-request", message="Old request", work_dir=tmp_path, objective="Research")
        assert not created and replay["status"] == "interrupting"
        release.set()
        assert old_worker_done.wait(3)
        with urllib.request.urlopen(request, timeout=10) as response:
            assert response.status == 200
            assert json.load(response)["status"] == "interrupted"
        assert (sid, tid) not in runtime.cancelled_turns
        replay, created = runtime.submit_turn(session_id=sid, client_turn_id="old-request", message="Old request", work_dir=tmp_path, objective="Research")
        assert not created and replay["status"] == "interrupted"
        fresh, _ = runtime.submit_turn(session_id=sid, client_turn_id="fresh-request", message="Fresh request", work_dir=tmp_path, objective="Research")
        assert runtime.wait_for_turn(session_id=sid, turn_id=fresh["turn_id"], timeout_sec=3)["response"]["message"] == "Fresh result"
        assert len(dispatches) == (1 if delay_stage == "context" else 2)
        assert handoffs == []
        assert store.load_turn(sid, tid)["status"] == "interrupted"
        assert store.load_session(sid)["status"] == "ready"
        assert [row["kind"] for row in store.events_after(sid, tid, None)].count("turn.interrupted") == 1
        assert not any(row["kind"] in {"turn.completed", "turn.failed"} for row in store.events_after(sid, tid, None))
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        server_thread.join(2)


def test_removed_manager_release_fails_before_starting_provider(tmp_path, monkeypatch):
    import loopx.chat.manager as manager

    store, sid, runtime = session_runtime(tmp_path, channel="manager")
    monkeypatch.setattr(manager, "__file__", str(tmp_path / "removed-release" / "chat" / "manager.py"))
    starts = []
    monkeypatch.setattr(runtime, "_start_adapter", lambda **kw: starts.append(kw))
    turn, _ = runtime.enqueue_turn(
        session_id=sid, client_turn_id="missing-manager-skill", message="Research cash flow",
        work_dir=tmp_path, objective="Research",
    )
    result = runtime.wait_for_turn(session_id=sid, turn_id=turn["turn_id"], timeout_sec=3)
    assert result["status"] == "failed"
    assert result["error_code"] == "runtime_unavailable"
    assert result.get("started_at") is None
    assert starts == []
    assert store.load_session(sid)["active_turn_id"] is None


def test_wait_for_preparation_failure_observes_released_session(
    tmp_path,
    monkeypatch,
):
    store, sid, runtime = session_runtime(tmp_path)
    queued, _ = store.create_queued_turn(
        sid,
        client_turn_id="settlement-publication",
        message="Research cash flow",
    )
    claimed = store.claim_next_queued_turn(sid)
    assert claimed is not None
    assert claimed["turn_id"] == queued["turn_id"]

    release_entered = threading.Event()
    allow_release = threading.Event()
    original_release = store.release_active_turn

    def blocked_release(*args, **kwargs):
        release_entered.set()
        assert allow_release.wait(3)
        return original_release(*args, **kwargs)

    monkeypatch.setattr(store, "release_active_turn", blocked_release)
    failure = threading.Thread(
        target=runtime._fail_queue_preparation,
        args=(sid, str(queued["turn_id"]), OSError("runtime removed")),
    )
    failure.start()
    assert release_entered.wait(3)

    observed = []
    waiter = threading.Thread(
        target=lambda: observed.append(
            runtime.wait_for_turn(
                session_id=sid,
                turn_id=str(queued["turn_id"]),
                timeout_sec=3,
            )
        )
    )
    waiter.start()
    waiter.join(0.05)
    assert waiter.is_alive()

    allow_release.set()
    failure.join(3)
    waiter.join(3)
    assert not failure.is_alive()
    assert not waiter.is_alive()
    assert observed[0]["status"] == "failed"
    assert store.load_session(sid)["active_turn_id"] is None


@pytest.mark.parametrize("error,code", [
    (OSError("private installation path"), "runtime_unavailable"),
    (CodexChatAgentError("Cannot restore", error_code="resume_failed", gate=None), "resume_failed"),
])
def test_lark_wait_receives_typed_failure_without_model_or_timeout(tmp_path, monkeypatch, error, code):
    store, sid, runtime = session_runtime(tmp_path)

    def preparation(*args, **kwargs):
        raise error

    monkeypatch.setattr(runtime, "_ensure_adapter", preparation)
    real_wait = runtime.wait_for_turn
    monkeypatch.setattr(runtime, "wait_for_turn", lambda **kw: real_wait(**kw, timeout_sec=3))
    with pytest.raises(LarkGoalTopicTurnFailed) as failure:
        answer_lark_goal_topic(
            route={"goal_id": "public-research", "session_id": sid,
                   "ingress_mode": "session_queue", "message_id": "om_public_question",
                   "topic_root_message_id": "om_public_root"},
            text="Research Microsoft's cash flow", work_dir=tmp_path,
            objective="Research", runtime_controller=runtime,
        )
    assert failure.value.error_code == code
    reply_code, reply = manager_failure_reply(failure.value)
    assert reply_code == code
    assert "修复后重试" in reply
    assert "private installation path" not in reply
    assert not store.queued_turns(sid)


@pytest.mark.parametrize("replacement", ["new_turn", "closed_session"])
def test_late_queue_recovery_preserves_current_session_claim(tmp_path, replacement):
    store, sid, runtime = session_runtime(tmp_path)
    original, _ = store.create_turn(sid, client_turn_id="old", message="Original request")
    entered, release = threading.Event(), threading.Event()

    class HealthBarrier:
        def healthcheck(self):
            entered.set()
            assert release.wait(5)
            return True

    runtime.adapters[sid] = HealthBarrier()
    runtime.resume_session_queue(session_id=sid, work_dir=tmp_path, objective="Research")
    worker = runtime.session_queue_threads[sid]
    try:
        assert entered.wait(5)
        peer = ChatSessionStore(tmp_path)
        peer.update_turn(sid, original["turn_id"], status="interrupted")
        assert peer.release_active_turn(
            sid, original["turn_id"], last_activity_at="2026-10-23T00:00:00Z", last_error_code=None,
        )
        if replacement == "new_turn":
            current, _ = peer.create_turn(sid, client_turn_id="new", message="New request after stop")
            peer.update_turn(sid, current["turn_id"], status="running")
        else:
            peer.update_session(sid, status="closed")
        expected = peer.load_session(sid)
        release.set()
        worker.join(5)
        assert not worker.is_alive()
        assert peer.load_session(sid) == expected
        if replacement == "new_turn":
            assert peer.load_turn(sid, current["turn_id"])["status"] == "running"
    finally:
        release.set()
        runtime.closed.set()
        worker.join(5)


def test_owned_queue_release_preserves_metadata_unless_explicitly_replaced(tmp_path):
    store = ChatSessionStore(tmp_path)
    session = store.create_session(
        goal_id="public-research", agent_id="codex",
        adapter_kind="codex_app_server", upstream_thread_id="public-thread",
    )
    sid = session["session_id"]
    turn, _ = store.create_turn(sid, client_turn_id="original", message="Original")
    store.update_session(sid, last_activity_at="2026-10-23T00:00:00Z", last_error_code="retained-diagnostic")
    assert store.release_active_turn(sid, turn["turn_id"])
    released = store.load_session(sid)
    assert released["status"] == "ready" and released["active_turn_id"] is None
    assert released["last_activity_at"] == "2026-10-23T00:00:00Z"
    assert released["last_error_code"] == "retained-diagnostic"
    next_turn, _ = store.create_turn(sid, client_turn_id="next", message="Next")
    assert store.release_active_turn(
        sid, next_turn["turn_id"], last_activity_at="2026-10-23T01:00:00Z", last_error_code=None,
    )
    assert store.load_session(sid)["last_activity_at"] == "2026-10-23T01:00:00Z"
    assert store.load_session(sid)["last_error_code"] is None


def test_reconcile_steering_delivery_shares_single_effect_runtime_request_scope(tmp_path, monkeypatch):
    import queue
    from types import SimpleNamespace
    from loopx.capabilities.native_chat.queued_admission import reconcile_steering_delivery
    from loopx.chat.agent import CodexChatAgentSession
    from loopx.control_plane import effect_runtime

    store, sid, controller = session_runtime(tmp_path)
    turn, _ = store.create_turn(sid, client_turn_id="steer-base", message="Base turn")
    store.create_ingress_receipt(
        sid,
        client_ingress_id="ingress-steer-1",
        mode="steer",
        message="Follow-up instruction",
    )
    native = CodexChatAgentSession(
        process=SimpleNamespace(poll=lambda: None),
        messages=queue.Queue(),
        thread_id="public-thread",
        work_dir=tmp_path,
    )
    adapter = CodexAppServerAdapter(native)
    monkeypatch.setattr(adapter, "healthcheck", lambda: True)
    monkeypatch.setattr(adapter, "steering_delivery_readback", lambda turn_id: [])
    controller.adapters[sid] = adapter

    seen_revisions: list[str | None] = []
    seen_effects: list[str] = []
    real_result = effect_runtime.effect_runtime_result

    def spy_result(effect, request, **kwargs):
        if effect == "chat.store.transact":
            return real_result(effect, request, **kwargs)
        seen_effects.append(effect)
        if effect == "chat.queue.steer_transcript":
            return {"append_message": True, "include_message_id": True}
        assert effect == "chat.queue.steering_readback"
        seen_revisions.append(effect_runtime._REQUEST_RUNTIME_REVISION.get())
        if request.get("inventory_complete"):
            return {"action": "confirmed"}
        return {"action": "read", "turn_id": "native-steer-1"}

    monkeypatch.setattr(effect_runtime, "effect_runtime_result", spy_result)
    receipt = {
        "client_ingress_id": "ingress-steer-1",
        "message": "Follow-up instruction",
        "native_steering": {"local_turn_id": turn["turn_id"], "queued_turn_id": None, "origin": "web"},
    }
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
    matched = reconcile_steering_delivery(controller, store.load_session(sid), receipt)
    assert matched is not None and matched["turn_id"] == turn["turn_id"]
    assert seen_effects == [
        "chat.queue.steering_readback",
        "chat.queue.steering_readback",
        "chat.queue.steer_transcript",
    ]
    assert len(seen_revisions) == 2
    assert all(revision is not None for revision in seen_revisions)
    assert len(set(seen_revisions)) == 1
    assert effect_runtime._REQUEST_RUNTIME_REVISION.get() is None
