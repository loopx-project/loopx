"""A dead Chat process releases execution, not the saved conversation."""

from contextlib import contextmanager
import json
import multiprocessing
from pathlib import Path
import threading
import time
import urllib.request

import pytest

from loopx.chat.runtime import ChatRuntimeController
from loopx.chat.server import ChatHTTPServer, ChatRequestHandler
from loopx.chat.store import ChatSessionStore
from loopx.capabilities.native_chat.project_context import ChatProjectContexts
from loopx.control_plane.effect_runtime import EffectRuntimeStartupError
from loopx.file_lock import LOCK_HOLDER_DEAD, lock_holder_liveness, try_exclusive_file_lock
from test_chat_ordinary_project import ordinary  # noqa: F401


class WaitingAdapter:
    upstream_thread_id = "saved-thread"

    def __init__(self, started) -> None:
        self.started = started

    def capabilities(self):
        return {}

    def healthcheck(self):
        return True

    def interrupt_turn(self, turn_id=None):
        pass

    def close_session(self):
        pass

    def start_turn(self, message, event_sink):
        event_sink("answer.delta", {"delta": "Saved partial answer."})
        self.started.send("started")
        threading.Event().wait(30)
        return {"message": "Late answer."}


class AnswerAdapter:
    upstream_thread_id = "saved-thread"

    def capabilities(self):
        return {}

    def healthcheck(self):
        return True

    def interrupt_turn(self, turn_id=None):
        pass

    def close_session(self):
        pass

    def start_turn(self, message, event_sink):
        return {"message": "Follow-up completed."}


def run_worker(root, sid, tid, started, workspace, codex_bin):
    runtime = ChatRuntimeController(
        store=ChatSessionStore(Path(root)), codex_bin=codex_bin,
        project_contexts=ChatProjectContexts([Path(workspace)] if workspace else [], workspace_grant="workspace_read"),
    )
    runtime._run_turn(
        session_id=sid, turn_id=tid, message="Keep this request.",
        attachments=[], adapter=WaitingAdapter(started),
    )


def session_and_turn(store, *, mode="managed_runtime", channel_id=None):
    session = store.create_session(
        goal_id="fixture", agent_id="codex", adapter_kind="codex_app_server",
        upstream_thread_id="saved-thread", session_mode=mode, channel_id=channel_id,
        host_surface="codex_app" if mode == "attached_host" else None,
    )
    sid = session["session_id"]
    turn, _ = store.create_turn(sid, client_turn_id="original", message="Keep this request.")
    return sid, turn["turn_id"]


def start_worker(root, sid, tid, *, workspace=None, codex_bin="unused"):
    context = multiprocessing.get_context("spawn")
    reader, writer = context.Pipe(duplex=False)
    child = context.Process(target=run_worker, args=(str(root), sid, tid, writer,
                                                    str(workspace) if workspace else None, str(codex_bin)))
    child.start()
    writer.close()
    if not reader.poll(15):
        child.kill()
        child.join(5)
        raise AssertionError("the real managed worker did not start")
    try:
        assert reader.recv() == "started"
    except EOFError:
        child.join(5)
        raise AssertionError(ChatSessionStore(root).load_turn(sid, tid)) from None
    reader.close()
    # Kill only after a real checkpoint: in-memory deltas cannot survive SIGKILL.
    store = ChatSessionStore(root)
    deadline = time.monotonic() + 3
    while not any(row["payload"].get("delta") == "Saved partial answer."
                  for row in store.events_after(sid, tid, None)):
        if time.monotonic() >= deadline:
            child.kill()
            child.join(5)
            raise AssertionError("the partial answer was not durably checkpointed")
        time.sleep(0.01)
    return child


def test_dead_worker_becomes_terminal_without_replay_and_followup_works(tmp_path):
    store = ChatSessionStore(tmp_path)
    sid, tid = session_and_turn(store)
    child = start_worker(tmp_path, sid, tid)
    # A second controller has no adapter, but the other service is still alive.
    restored = ChatRuntimeController(store=store, codex_bin="unused")
    try:
        restored.recover_exited_turn(sid, tid)
        assert store.load_turn(sid, tid)["status"] in {"starting", "running"}
        assert store.load_session(sid)["active_turn_id"] == tid
        child.kill()
        child.join(5)
        assert not child.is_alive()

        restored.recover_exited_turn(sid, tid)
        failed = store.load_turn(sid, tid)
        assert failed["status"] == "failed"
        assert failed["error_code"] == "server_restarted"
        assert failed["message"] == "Keep this request."
        assert "not retried automatically" in failed["error"]
        assert store.load_session(sid)["active_turn_id"] is None
        assert store.load_session(sid)["upstream_thread_id"] == "saved-thread"
        assert store.load_session(sid)["status"] == "ready"
        events = store.events_after(sid, tid, None)
        assert any(row["payload"].get("delta") == "Saved partial answer." for row in events)
        assert sum(row["kind"] == "turn.failed" for row in events) == 1
        assert [row["text"] for row in store.messages(sid) if row["role"] == "user"] == ["Keep this request."]

        restored.recover_exited_turn(sid, tid)
        assert store.events_after(sid, tid, None) == events
        followup, _ = store.create_turn(sid, client_turn_id="followup", message="Continue here.")
        restored._run_turn(session_id=sid, turn_id=followup["turn_id"],
                           message="Continue here.", attachments=[], adapter=AnswerAdapter())
        assert store.load_turn(sid, followup["turn_id"])["status"] == "completed"
        assert store.load_turn(sid, tid) == failed
        assert store.load_session(sid)["active_turn_id"] is None
    finally:
        if child.is_alive():
            child.kill()
        child.join(5)
        restored.close()


def test_legacy_turn_without_execution_evidence_is_not_guessed_dead(tmp_path):
    store = ChatSessionStore(tmp_path)
    sid, tid = session_and_turn(store)
    store.update_turn(sid, tid, status="running")
    runtime = ChatRuntimeController(store=store, codex_bin="unused")
    try:
        before = store.session_snapshot(sid)
        runtime.recover_exited_turn(sid)
        assert store.session_snapshot(sid) == before
    finally:
        runtime.close()


def test_replacement_holder_invalidates_the_pre_fence_death_observation(tmp_path, monkeypatch):
    store = ChatSessionStore(tmp_path)
    sid, tid = session_and_turn(store)
    child = start_worker(tmp_path, sid, tid)
    runtime = ChatRuntimeController(store=store, codex_bin="unused")
    try:
        child.kill()
        child.join(5)
        before = store.session_snapshot(sid)

        @contextmanager
        def replacement_before_fence(path, **kwargs):
            # A real new holder wins between the initial death read and the
            # recovery's acquisition. A clean release is not proof of death.
            with try_exclusive_file_lock(path) as replacement:
                assert replacement is not None
            with try_exclusive_file_lock(path, **kwargs) as fence:
                yield fence

        monkeypatch.setattr("loopx.file_lock.try_exclusive_file_lock", replacement_before_fence)
        runtime.recover_exited_turn(sid, tid)
        assert store.session_snapshot(sid) == before
    finally:
        if child.is_alive():
            child.kill()
        child.join(5)
        runtime.close()


def test_attached_turn_is_not_recovered_as_local_managed_execution(tmp_path):
    store = ChatSessionStore(tmp_path)
    sid, tid = session_and_turn(store, mode="attached_host")
    child = start_worker(tmp_path, sid, tid)
    runtime = ChatRuntimeController(store=store, codex_bin="unused")
    try:
        child.kill()
        child.join(5)
        before = store.session_snapshot(sid)
        runtime.recover_exited_turn(sid, tid)
        assert store.session_snapshot(sid) == before
    finally:
        if child.is_alive():
            child.kill()
        child.join(5)
        runtime.close()


@pytest.mark.parametrize("read_events", [True, False])
def test_http_reconnect_or_followup_releases_dead_execution(ordinary, read_events):  # noqa: F811
    store, runtime, contexts, request, capture, fake, workspace = ordinary
    code, opened = request("/api/chat/sessions", {
        "context_kind": "project", "project_ref": contexts.available()[0]["project_ref"],
    })
    assert code == 201
    sid = opened["session_id"]
    turn, _ = store.create_turn(sid, client_turn_id="original", message="Keep this request.")
    tid = turn["turn_id"]
    child = start_worker(store.root.parent, sid, tid, workspace=workspace, codex_bin=fake)
    # A second real HTTP endpoint over this same owner-local store, as after
    # the native supervisor replaced the exited Chat service.
    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.chat_store, server.runtime_controller = store, runtime
    server.runtime_root, server.registry_path = store.root.parent, None
    server.verbose = False
    serving = threading.Thread(target=server.serve_forever, daemon=True)
    serving.start()
    try:
        child.kill()
        child.join(5)
        if read_events:
            host, port = server.server_address
            with urllib.request.urlopen(
                f"http://{host}:{port}/api/chat/sessions/{sid}/turns/{tid}/events", timeout=3,
            ) as response:
                events = response.read().decode()
            assert 'event: turn.failed' in events and 'server_restarted' in events
        code, followup = request(f"/api/chat/sessions/{sid}/turns", {
            "client_turn_id": "followup", "message": "Continue here.",
        })
        assert code == 202, followup
        assert runtime.wait_for_turn(session_id=sid, turn_id=followup["turn_id"], timeout_sec=10)["status"] == "completed"
        assert store.load_turn(sid, tid)["error_code"] == "server_restarted"
        assert len(store.list_sessions()) == 1
        assert store.load_session(sid)["active_turn_id"] is None
        calls = [json.loads(row) for row in capture.read_text().splitlines()]
        assert sum(row.get("method") == "turn/start" for row in calls) == 1
    finally:
        if child.is_alive():
            child.kill()
        child.join(5)
        server.shutdown()
        server.server_close()
        serving.join(2)
        runtime.close()


def test_task_receipt_recovers_only_its_original_execution(ordinary):  # noqa: F811
    store, _, _, request, capture, _, _ = ordinary
    sid, old_id = session_and_turn(store, channel_id="task.cart")
    store.update_turn(sid, old_id, status="completed")
    store.release_active_turn(sid, old_id)
    turn, _ = store.create_turn(sid, client_turn_id="later", message="Find the tax rate.")
    tid = turn["turn_id"]
    child = start_worker(store.root.parent, sid, tid)
    scope = f"/api/chat/sessions/{sid}?message_limit=200"
    receipt = "&task_goal_id=fixture&task_todo_id=cart"
    try:
        active = request(scope + f"&turn_id={tid}" + receipt)[1]["selected_turn"]
        assert active["status"] in {"starting", "running"} and not active["terminal"]
        child.kill()
        child.join(5)
        assert not child.is_alive()

        assert request(scope + f"&turn_id={tid}&task_goal_id=fixture&task_todo_id=other")[0] == 400
        assert request(scope + f"&turn_id={tid}&task_goal_id=other&task_todo_id=cart")[0] == 400
        assert request(scope + f"&turn_id={tid}")[1]["selected_turn"] == active
        assert request(scope + f"&turn_id={old_id}" + receipt)[1]["selected_turn"]["status"] == "completed"
        assert store.load_turn(sid, tid)["status"] == active["status"]

        assert request(scope + f"&turn_id={tid}" + receipt + "&message_cursor=invalid")[0] == 400
        assert store.load_turn(sid, tid)["status"] == active["status"]

        code, observed = request(scope + f"&turn_id={tid}" + receipt)
        assert code == 200
        assert observed["selected_turn"]["turn_id"] == tid
        assert observed["selected_turn"]["status"] == "failed"
        assert observed["selected_turn"]["terminal"]
        assert "You can continue with a follow-up" in observed["selected_turn"]["error"]
        assert store.load_turn(sid, old_id)["status"] == "completed"
        assert store.load_session(sid)["active_turn_id"] is None
        code, repeat = request(scope + f"&turn_id={tid}" + receipt)
        assert code == 200 and repeat == observed
        assert sum(row["kind"] == "turn.failed" for row in store.events_after(sid, tid, None)) == 1
        assert sum(row.get("role") == "error" for row in observed["messages"]) == 1
        assert not capture.exists() or "turn/start" not in capture.read_text()
    finally:
        if child.is_alive():
            child.kill()
        child.join(5)


@pytest.mark.parametrize("status", ["failed", "timed_out"])
def test_task_receipt_reads_failure_before_message_append(ordinary, status):  # noqa: F811
    store, _, _, request, _, _, _ = ordinary
    sid, tid = session_and_turn(store, channel_id="task.cart")
    error = "The original execution stopped while reading the cart fixture."
    store.update_turn(sid, tid, status=status, error=error, error_code="runtime_error")

    scope = f"/api/chat/sessions/{sid}?message_limit=200&turn_id={tid}"
    code, observed = request(scope + "&task_goal_id=fixture&task_todo_id=cart")
    assert code == 200
    assert observed["selected_turn"] == {"turn_id": tid, "status": status, "terminal": True, "error": error}
    assert not any(row["role"] == "error" for row in observed["messages"])
    assert "error" not in request(scope)[1]["selected_turn"]

    store.append_message(sid, role="error", text=error, turn_id=tid)
    _, complete = request(scope + "&task_goal_id=fixture&task_todo_id=cart")
    assert complete["selected_turn"] == observed["selected_turn"]
    assert [row["text"] for row in complete["messages"] if row["role"] == "error"] == [error]


@pytest.mark.parametrize("failure_stage", ["decision", "initial_write"])
@pytest.mark.parametrize("retry_route", ["snapshot", "events", "followup"])
def test_failed_recovery_preserves_execution_proof_for_http_retry(ordinary, monkeypatch, failure_stage, retry_route):  # noqa: F811
    store, runtime, contexts, request, capture, fake, workspace = ordinary
    code, opened = request("/api/chat/sessions", {
        "context_kind": "project", "project_ref": contexts.available()[0]["project_ref"],
    })
    assert code == 201
    sid = opened["session_id"]
    turn, _ = store.create_turn(sid, client_turn_id="original", message="Keep this request.")
    tid = turn["turn_id"]
    child = start_worker(store.root.parent, sid, tid, workspace=workspace, codex_bin=fake)
    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.chat_store, server.runtime_controller = store, runtime
    server.runtime_root, server.registry_path = store.root.parent, None
    server.verbose = False
    serving = threading.Thread(target=server.serve_forever, daemon=True)
    serving.start()
    try:
        child.kill()
        child.join(5)
        path = store.turn_execution_lock_path(sid, tid)
        original_holder = lock_holder_liveness(path)
        assert original_holder[0] == LOCK_HOLDER_DEAD
        upstream_thread = store.load_session(sid)["upstream_thread_id"]

        def unavailable(*args, **kwargs):
            if failure_stage == "decision":
                raise EffectRuntimeStartupError("Temporary decision transport failure", diagnostic_code="runtime_unavailable")
            raise OSError("Temporary terminal write failure")

        with monkeypatch.context() as fault:
            if failure_stage == "decision":
                fault.setattr("loopx.chat.runtime.managed_turn_recovery_allowed", unavailable)
            else:
                fault.setattr(store, "update_turn", unavailable)
            with pytest.raises((EffectRuntimeStartupError, OSError)):
                runtime.recover_exited_turn(sid, tid)

        # A non-executing recovery attempt must not consume or replace the
        # dead worker's proof, even when its typed owner or first write fails.
        assert lock_holder_liveness(path) == original_holder
        with try_exclusive_file_lock(path, preserve_holder=True) as recovery_fence:
            assert recovery_fence is not None
            with try_exclusive_file_lock(path) as executor_fence:
                assert executor_fence is None
            assert lock_holder_liveness(path) == original_holder
        assert store.load_session(sid)["active_turn_id"] == tid
        assert not any(row["kind"] == "turn.failed" for row in store.events_after(sid, tid, None))
        host, port = server.server_address
        if retry_route == "snapshot":
            with urllib.request.urlopen(f"http://{host}:{port}/api/chat/sessions/{sid}", timeout=5) as response:
                assert json.load(response)["session"]["active_turn_id"] is None
        elif retry_route == "events":
            with urllib.request.urlopen(f"http://{host}:{port}/api/chat/sessions/{sid}/turns/{tid}/events", timeout=5) as response:
                payload = response.read().decode()
            assert "event: turn.failed" in payload and "server_restarted" in payload

        code, followup = request(f"/api/chat/sessions/{sid}/turns", {
            "client_turn_id": "followup", "message": "Continue here.",
        })
        assert code == 202, followup
        assert runtime.wait_for_turn(session_id=sid, turn_id=followup["turn_id"], timeout_sec=10)["status"] == "completed"
        runtime.recover_exited_turn(sid, tid)
        assert store.load_turn(sid, tid)["error_code"] == "server_restarted"
        assert store.load_session(sid)["active_turn_id"] is None
        assert store.load_session(sid)["upstream_thread_id"] == upstream_thread
        events = store.events_after(sid, tid, None)
        assert sum(row["kind"] == "turn.failed" for row in events) == 1
        assert any(row["payload"].get("delta") == "Saved partial answer." for row in events)
        calls = [json.loads(row) for row in capture.read_text().splitlines()]
        assert sum(row.get("method") == "turn/start" for row in calls) == 1
    finally:
        if child.is_alive():
            child.kill()
        child.join(5)
        server.shutdown()
        server.server_close()
        serving.join(2)
        runtime.close()


@pytest.mark.parametrize(
    ("failure_stage", "method"),
    [
        ("event_write", "append_event"),
        ("message_write", "append_message"),
        ("claim_release", "release_active_turn"),
    ],
)
def test_partial_terminalization_finishes_on_the_next_read(ordinary, monkeypatch, failure_stage, method):  # noqa: F811
    store, runtime, contexts, request, capture, fake, workspace = ordinary
    code, opened = request("/api/chat/sessions", {
        "context_kind": "project", "project_ref": contexts.available()[0]["project_ref"],
    })
    assert code == 201
    sid = opened["session_id"]
    turn, _ = store.create_turn(sid, client_turn_id="original", message="Keep this request.")
    tid = turn["turn_id"]
    child = start_worker(store.root.parent, sid, tid, workspace=workspace, codex_bin=fake)
    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.chat_store, server.runtime_controller = store, runtime
    server.runtime_root, server.registry_path = store.root.parent, None
    server.verbose = False
    serving = threading.Thread(target=server.serve_forever, daemon=True)
    serving.start()
    try:
        child.kill()
        child.join(5)
        original = getattr(store, method)
        attempts = {"count": 0}

        def temporary_failure(*args, **kwargs):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise OSError("Temporary terminal write failure")
            return original(*args, **kwargs)

        with monkeypatch.context() as fault:
            fault.setattr(store, method, temporary_failure)
            with pytest.raises(OSError):
                runtime.recover_exited_turn(sid, tid)
        # The state was persisted as failed before the follow-up write failed.
        assert store.load_turn(sid, tid)["status"] == "failed"
        assert store.load_turn(sid, tid)["error_code"] == "server_restarted"
        host, port = server.server_address
        with urllib.request.urlopen(
            f"http://{host}:{port}/api/chat/sessions/{sid}", timeout=5,
        ) as response:
            snapshot = json.load(response)
        assert snapshot["session"]["active_turn_id"] is None
        events = store.events_after(sid, tid, None)
        assert sum(row["kind"] == "turn.failed" for row in events) == 1, failure_stage
        assert any(row["payload"].get("delta") == "Saved partial answer." for row in events)
        assert sum(
            row.get("role") == "error" and row.get("turn_id") == tid
            for row in store.messages(sid)
        ) == 1, failure_stage
        # Repeated reads and recovery must not append another terminal record.
        with urllib.request.urlopen(
            f"http://{host}:{port}/api/chat/sessions/{sid}/turns/{tid}/events", timeout=5,
        ) as response:
            assert "server_restarted" in response.read().decode()
        runtime.recover_exited_turn(sid, tid)
        assert sum(row["kind"] == "turn.failed" for row in store.events_after(sid, tid, None)) == 1
        assert sum(
            row.get("role") == "error" and row.get("turn_id") == tid
            for row in store.messages(sid)
        ) == 1
        code, followup = request(f"/api/chat/sessions/{sid}/turns", {
            "client_turn_id": "followup", "message": "Continue here.",
        })
        assert code == 202, followup
        assert runtime.wait_for_turn(
            session_id=sid, turn_id=followup["turn_id"], timeout_sec=10,
        )["status"] == "completed"
        calls = [json.loads(row) for row in capture.read_text().splitlines()]
        assert sum(row.get("method") == "turn/start" for row in calls) == 1
    finally:
        if child.is_alive():
            child.kill()
        child.join(5)
        server.shutdown()
        server.server_close()
        serving.join(2)
        runtime.close()


def _hold_execution_lock(lock_path_str: str, ready: object) -> None:
    from loopx.file_lock import exclusive_file_lock

    with exclusive_file_lock(
        Path(lock_path_str),
        agent_id="loopx-chat",
        operation="execute_chat_turn",
        policy="single_flight",
        timeout_seconds=5.0,
    ):
        ready.set()  # type: ignore[attr-defined]
        time.sleep(60)


def _create_managed_running_orphan(
    store: ChatSessionStore, *, workspace: Path, agent_id: str, client_turn_id: str,
) -> tuple[str, str]:
    session = store.create_session(
        goal_id="goal-orphan-recovery",
        agent_id="codex-app",
        adapter_kind="codex-app-server",
        upstream_thread_id=f"thread-{agent_id}",
        channel_id=f"agent.{agent_id}",
        managed_agent_id=agent_id,
        managed_workspace_path=str(workspace.resolve()),
    )
    store.update_session(session["session_id"], continue_goal=True)
    turn, created = store.create_turn(
        session["session_id"],
        message="Advance the currently admitted native LoopX work.",
        origin="native_loopx",
        client_turn_id=client_turn_id,
    )
    assert created
    tid = str(turn["turn_id"])
    store.update_turn(session["session_id"], tid, status="running", upstream_turn_id=f"up-{agent_id}")
    store.update_session(session["session_id"], status="busy", active_turn_id=tid)
    return str(session["session_id"]), tid


@pytest.mark.parametrize("full_disk", [False, True])
def test_poll_recovers_ended_worker_while_chat_process_survives(tmp_path, monkeypatch, full_disk):
    import errno
    import os

    from loopx.chat.runtime import WORKER_EXITED_CODE
    from loopx.file_lock import try_execution_file_lock
    from loopx.managed_runtime import session_poll

    store = ChatSessionStore(tmp_path / "chat")
    runtime = ChatRuntimeController(store=store, codex_bin="must-not-execute")
    monkeypatch.setattr(session_poll, "reconcile_inbox", lambda *_a, **_kw: None)
    sid, tid = _create_managed_running_orphan(
        store, workspace=tmp_path, agent_id="worker", client_turn_id="lost-write",
    )
    path = store.turn_execution_lock_path(sid, tid)
    original_open = os.open

    def no_space(name, flags, *args, **kwargs):
        if flags & os.O_CREAT and str(name).startswith(f"{path}.ts-effect.lock."):
            raise OSError(errno.ENOSPC, "disk full")
        return original_open(name, flags, *args, **kwargs)

    try:
        with monkeypatch.context() as fault:
            with try_execution_file_lock(path, agent_id="loopx-chat", operation="execute_chat_turn") as held:
                assert held is not None
                assert not session_poll.idle_for_poll(runtime, store.load_session(sid), {})
                assert store.load_turn(sid, tid)["status"] == "running"
                if full_disk:
                    # Neither holder metadata nor the release claim can be written.
                    fault.setattr(os, "open", no_space)
                    fault.setattr("loopx.file_lock._mark_released", lambda *a, **kw: None)
        assert Path(f"{path}.ts-effect.lock").exists() == full_disk
        runtime.turn_done_events[(sid, tid)] = threading.Event()
        try:
            assert not session_poll.idle_for_poll(runtime, store.load_session(sid), {})
            assert store.load_turn(sid, tid)["status"] == "running"
        finally:
            runtime.turn_done_events.pop((sid, tid))
        assert session_poll.idle_for_poll(runtime, store.load_session(sid), {})
        assert store.load_turn(sid, tid)["error_code"] == WORKER_EXITED_CODE
        assert store.load_session(sid)["active_turn_id"] is None
        assert session_poll.idle_for_poll(runtime, store.load_session(sid), {})
        assert sum(e["kind"] == "turn.failed" for e in store.events_after(sid, tid, None)) == 1
    finally:
        runtime.close()


def test_managed_orphan_dead_pid_recovered_on_startup_and_idle_poll_without_touching_live_pid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.managed_runtime import session_poll

    store = ChatSessionStore(tmp_path / "chat")
    runtime = ChatRuntimeController(store=store, codex_bin="must-not-execute")
    monkeypatch.setattr(session_poll, "reconcile_inbox", lambda *_a, **_kw: None)

    sid_poll, tid_poll = _create_managed_running_orphan(store, workspace=tmp_path, agent_id="worker-poll", client_turn_id="c-poll")
    sid_boot, tid_boot = _create_managed_running_orphan(store, workspace=tmp_path, agent_id="worker-boot", client_turn_id="c-boot")
    sid_live, tid_live = _create_managed_running_orphan(store, workspace=tmp_path, agent_id="worker-live", client_turn_id="c-live")

    ctx = multiprocessing.get_context("spawn")
    children: list[multiprocessing.Process] = []
    try:
        for sid, tid in ((sid_poll, tid_poll), (sid_boot, tid_boot), (sid_live, tid_live)):
            ready = ctx.Event()
            lock_path = store.turn_execution_lock_path(sid, tid)
            proc = ctx.Process(target=_hold_execution_lock, args=(str(lock_path), ready))
            proc.start()
            children.append(proc)
            assert ready.wait(10)

        # While all PIDs are alive, neither startup sweep nor idle_for_poll touches any running turn.
        assert runtime.recover_dead_execution_turns() == 0
        for sid, tid in ((sid_poll, tid_poll), (sid_boot, tid_boot), (sid_live, tid_live)):
            sess = store.load_session(sid)
            assert sess is not None and sess["active_turn_id"] == tid
            assert session_poll.idle_for_poll(runtime, sess, {}) is False
            assert store.load_turn(sid, tid)["status"] == "running"

        # Kill only the poll and boot workers; keep sid_live alive.
        for proc in children[:2]:
            proc.kill()
            proc.join(5)

        # 1) idle_for_poll recovers the dead-PID orphan and immediately yields idle=True.
        poll_sess = store.load_session(sid_poll)
        assert poll_sess is not None
        assert session_poll.idle_for_poll(runtime, poll_sess, {}) is True
        poll_after = store.load_session(sid_poll)
        poll_turn = store.load_turn(sid_poll, tid_poll)
        assert poll_after is not None and poll_after["active_turn_id"] is None and poll_after["status"] == "ready"
        assert poll_turn is not None and poll_turn["status"] == "failed" and poll_turn["error_code"] == "server_restarted"

        # 2) Startup sweep recovers sid_boot while leaving sid_live untouched.
        assert runtime.recover_dead_execution_turns() == 1
        boot_after = store.load_session(sid_boot)
        boot_turn = store.load_turn(sid_boot, tid_boot)
        assert boot_after is not None and boot_after["active_turn_id"] is None and boot_after["status"] == "ready"
        assert boot_turn is not None and boot_turn["status"] == "failed" and boot_turn["error_code"] == "server_restarted"

        live_after = store.load_session(sid_live)
        live_turn = store.load_turn(sid_live, tid_live)
        assert live_after is not None and live_after["active_turn_id"] == tid_live and live_after["status"] == "busy"
        assert live_turn is not None and live_turn["status"] == "running"
    finally:
        for proc in children:
            if proc.is_alive():
                proc.kill()
            proc.join(5)
        runtime.close()


@pytest.mark.parametrize("change", [
    {}, {"status": "completed"}, {"delta_count": 1}, {"upstream_turn_id": "up-1"},
    {"loopx_request": {"work_kind": "native_turn"}},
])
def test_event_compaction_preserves_unstarted_failed_monitor_turn_phases(tmp_path: Path, change) -> None:
    from loopx.chat.store import CHAT_TURN_SCHEMA_VERSION

    failed_monitor = {
        "schema_version": CHAT_TURN_SCHEMA_VERSION, "session_id": "s", "turn_id": "t",
        "completed_at": "2020-01-01T00:00:00Z",
        "status": "failed",
        "origin": "native_loopx",
        "response": None,
        "upstream_turn_id": None,
        "delta_count": 0,
        "loopx_request": {"operation": "native_turn", "work_kind": "monitor"},
    }
    path = tmp_path / "chat/sessions/s/turns/t.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({**failed_monitor, **change}))
    events = path.with_name("t.events.jsonl")
    phase = json.dumps({"sequence": 1, "event_id": "1", "kind": "agent.phase"}) + "\n"
    events.write_text(phase)
    store = ChatSessionStore(tmp_path, compact_on_init=False)
    assert store.compact_completed_events(older_than_hours=0) == int(bool(change))
    assert events.read_text() == ("" if change else phase)


def test_ts_effect_lock_blocks_python_execution_and_recovery(tmp_path: Path) -> None:
    """A live TS `.ts-effect.lock` must block Python `_run_turn` and `recover_exited_turn`."""
    from types import SimpleNamespace

    from loopx.file_lock import LockAcquisitionPolicy, exclusive_mutation_file_lock

    store = ChatSessionStore(tmp_path)
    sid, tid = session_and_turn(store)
    runtime = ChatRuntimeController(store=store, codex_bin="unused")
    lock_path = store.turn_execution_lock_path(sid, tid)
    try:
        with exclusive_mutation_file_lock(
            lock_path,
            policy=LockAcquisitionPolicy.SINGLE_FLIGHT,
            timeout_seconds=0.0,
            agent_id="loopx-chat",
            operation="execute_chat_turn",
        ):
            before = store.load_turn(sid, tid)
            assert before is not None and before["status"] == "queued"
            # Both execution and recovery must yield immediately without mutating turn state.
            runtime._run_turn(
                session_id=sid,
                turn_id=tid,
                message="blocked by ts lock",
                attachments=[],
                adapter=SimpleNamespace(healthcheck=lambda: True),  # type: ignore[arg-type]
            )
            runtime.recover_exited_turn(sid, tid)
            after = store.load_turn(sid, tid)
            assert after is not None and after["status"] == "queued"
    finally:
        runtime.close()


def test_try_execution_file_lock_propagates_body_timeout_and_releases_on_contention(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Body LockAcquireTimeoutError must propagate untouched (no double-yield) and release locks."""
    from loopx import file_lock
    from loopx.file_lock import LockAcquireTimeoutError

    lock_path = tmp_path / "turn.lock"

    # 1) Exception raised inside the with-body propagates as the exact exception and releases locks.
    body_err = LockAcquireTimeoutError(
        incident={"holder": {"pid": 12345}},
        incident_recorded=False,
        incident_channel="test",
    )
    with pytest.raises(LockAcquireTimeoutError) as exc_info:
        with file_lock.try_execution_file_lock(
            lock_path,
            agent_id="loopx-chat",
            operation="execute_chat_turn",
        ) as ownership:
            assert ownership is not None
            raise body_err
    assert exc_info.value is body_err

    # Locks were released cleanly: a subsequent acquire succeeds immediately.
    with file_lock.try_execution_file_lock(
        lock_path,
        agent_id="loopx-chat",
        operation="execute_chat_turn",
    ) as ownership:
        assert ownership is not None

    # 2) Contention on the outer marker lock yields None cleanly.
    from loopx.file_lock import LockAcquisitionPolicy, exclusive_mutation_file_lock

    with exclusive_mutation_file_lock(
        lock_path,
        policy=LockAcquisitionPolicy.SINGLE_FLIGHT,
        timeout_seconds=0.0,
        agent_id="loopx-chat",
        operation="execute_chat_turn",
    ):
        with file_lock.try_execution_file_lock(
            lock_path,
            agent_id="loopx-chat",
            operation="execute_chat_turn",
        ) as ownership:
            assert ownership is None

    # 3) Contention on the inner kernel lock yields None AND releases the outer marker lock.
    @contextmanager
    def busy_kernel_lock(*_args, **_kwargs):
        raise LockAcquireTimeoutError(
            incident={"holder": {"pid": 99999}},
            incident_recorded=False,
            incident_channel="test",
        )
        yield  # pragma: no cover

    monkeypatch.setattr(file_lock, "try_exclusive_file_lock", busy_kernel_lock)
    with file_lock.try_execution_file_lock(
        lock_path,
        agent_id="loopx-chat",
        operation="execute_chat_turn",
    ) as ownership:
        assert ownership is None

    # Verify outer marker lock is NOT held after inner acquisition failed.
    with exclusive_mutation_file_lock(
        lock_path,
        policy=LockAcquisitionPolicy.SINGLE_FLIGHT,
        timeout_seconds=0.0,
        agent_id="loopx-chat",
        operation="execute_chat_turn",
    ):
        pass

    # 4) Inner acquisition raising a non-timeout OSError propagates AND releases outer marker lock.
    @contextmanager
    def failing_kernel_lock(*_args, **_kwargs):
        raise OSError("inner failure")
        yield  # pragma: no cover

    monkeypatch.setattr(file_lock, "try_exclusive_file_lock", failing_kernel_lock)
    with pytest.raises(OSError, match="inner failure"):
        with file_lock.try_execution_file_lock(
            lock_path,
            agent_id="loopx-chat",
            operation="execute_chat_turn",
        ):
            pytest.fail("body must not execute when inner lock acquisition raises")

    with exclusive_mutation_file_lock(
        lock_path,
        policy=LockAcquisitionPolicy.SINGLE_FLIGHT,
        timeout_seconds=0.0,
        agent_id="loopx-chat",
        operation="execute_chat_turn",
    ):
        pass

    # 5) Real kernel contention (try_exclusive_file_lock yielding None) releases outer marker lock
    #    BEFORE yielding None to the caller's body.
    @contextmanager
    def contended_kernel_lock(*_args, **_kwargs):
        yield None

    monkeypatch.setattr(file_lock, "try_exclusive_file_lock", contended_kernel_lock)
    with file_lock.try_execution_file_lock(
        lock_path,
        agent_id="loopx-chat",
        operation="execute_chat_turn",
    ) as ownership:
        assert ownership is None
        with exclusive_mutation_file_lock(
            lock_path,
            policy=LockAcquisitionPolicy.SINGLE_FLIGHT,
            timeout_seconds=0.0,
            agent_id="loopx-chat",
            operation="execute_chat_turn",
        ):
            pass


@pytest.mark.parametrize("partial", [False, True])
def test_startup_recovers_released_managed_worker_once(tmp_path, partial):
    from loopx.chat.runtime import WORKER_EXITED_CODE, WORKER_EXITED_MESSAGE
    from loopx.file_lock import try_execution_file_lock

    store = ChatSessionStore(tmp_path / "chat")
    runtime = ChatRuntimeController(store=store, codex_bin="must-not-execute")
    sid, tid = _create_managed_running_orphan(
        store, workspace=tmp_path, agent_id="worker", client_turn_id="unfinished",
    )
    path = store.turn_execution_lock_path(sid, tid)
    try:
        with try_execution_file_lock(path, agent_id="loopx-chat", operation="execute_chat_turn") as held:
            assert held is not None
            assert runtime.recover_dead_execution_turns() == 0
        assert lock_holder_liveness(path)[0] == "released"
        if partial:
            # Failure persisted, but the worker lost its event and session release.
            store.update_turn(sid, tid, status="failed", error_code=WORKER_EXITED_CODE,
                              error=WORKER_EXITED_MESSAGE, completed_at=store.load_turn(sid, tid)["created_at"])
        assert runtime.recover_dead_execution_turns() == 1
        assert runtime.recover_dead_execution_turns() == 0
        assert store.load_session(sid)["active_turn_id"] is None
        turn = store.load_turn(sid, tid)
        assert turn["status"] == "failed" and turn["error_code"] == WORKER_EXITED_CODE
        assert turn["upstream_turn_id"] == "up-worker"
        assert sum(e["kind"] == "turn.failed" for e in store.events_after(sid, tid, None)) == 1
        assert not runtime.adapters
    finally:
        runtime.close()
