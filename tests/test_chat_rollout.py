"""Exercise the real Chat HTTP and Session queue across consecutive POSIX worker handoffs."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import http.client
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import time

import pytest

from loopx.chat.store import ChatSessionStore
from loopx.hosts import chat_rollout
from loopx.release_manifest import release_runtime_identity
from test_chat_ordinary_project import ordinary as ordinary_fixture

ordinary = ordinary_fixture
pytestmark = pytest.mark.skipif(not hasattr(socket, "send_fds"), reason="requires POSIX descriptor passing")


def until(condition):
    deadline = time.monotonic() + 25
    while not condition():
        assert time.monotonic() < deadline, "condition not reached"
        time.sleep(.04)


@pytest.mark.parametrize("late_failure", [False, True])
def test_rolling_http(ordinary, tmp_path, monkeypatch, late_failure):
    # The supervisor and workers inherit this directory. A relative HOME keeps
    # the Unix control socket short even under a deeply nested pytest root.
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", "home")
    run_roll(ordinary, tmp_path, late_failure)


def run_roll(ordinary, tmp_path, late_failure):
    _, _, _, _, capture, fake, workspace = ordinary
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    root = tmp_path / "releases"
    runtime = tmp_path / "isolated"
    store = ChatSessionStore(runtime)
    binding = "a" * 32
    script = fake.read_text()
    targets = {}
    for name in ("first", "second", "third", "broken"):
        version = root / name
        (version / "scripts").mkdir(parents=True)
        (version / "loopx/hosts").mkdir(parents=True)
        (version / "loopx/hosts/chat_rollout.py").touch()
        (version / "release.json").write_text(json.dumps({"release_id": name, "source": {"git_commit": name}}))
        targets[name] = release_runtime_identity(version)
        adapter = version / "codex"
        source = script.replace(str(capture), str(version / "calls"))
        # Codex keeps one native writer per thread until the adapter exits.
        # Distinct processes sharing the same durable thread must contend.
        source = source.replace('"durable-thread"', 'thread_id').replace(
            '    elif method in {"thread/start", "thread/resume"}:',
            '''    elif method in {"thread/start", "thread/resume"}:
        import fcntl, uuid
        thread_id = request["params"].get("threadId") or str(uuid.uuid4())
        writer = open(%r + "/" + thread_id, "a")
        try:
            fcntl.flock(writer, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(json.dumps({"id": request_id, "error": {"code": -32000, "message": "already owned"}}), flush=True)
            continue''' % str(tmp_path))
        adapter.write_text(source)
        adapter.chmod(0o700)
        if name != "broken":
            (version / "index.html").write_text(name)
        launcher = version / "scripts/loopx"
        launcher.write_text(f"""#!{sys.executable}
import os,sys
from pathlib import Path
sys.path.insert(0, {str(Path(__file__).resolve().parents[1])!r})
os.environ["LOOPX_RELEASE_ROOT"] = {str(version)!r}
from loopx.hosts import chat_rollout
from loopx.chat.server import serve_chat
if chat_rollout.BINDING in os.environ:
    chat_rollout.serve_supervised('127.0.0.1', {port}, root=Path({str(version)!r}))
else:
    if {name == "second" and not late_failure!r}:
        import threading
        def simulate_worker_loss():
            marker = Path({str(tmp_path / "drop-worker")!r})
            while not marker.exists():
                time.sleep(.02)
            marker.unlink()
            os._exit(1)
        import time
        threading.Thread(target=simulate_worker_loss, daemon=True).start()
    if {late_failure and name == "second"!r}:
        from loopx.chat.runtime import ChatRuntimeController
        def fail(_):
            raise RuntimeError("injected start failure")
        ChatRuntimeController.resume_creation_requests = fail
    serve_chat(registry_path=Path({str(tmp_path / "absent.json")!r}), runtime_root_override=Path({str(runtime)!r}),
               host='127.0.0.1', port={port}, assets_dir=Path({str(version)!r}), codex_bin={str(adapter)!r},
               scan_roots=[Path({str(workspace)!r})], project_workspace_grant="workspace_read")
    Path({str(version / "exited")!r}).touch()
""")
        launcher.chmod(0o700)

    def request(path, body=None):
        with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=12)) as client:
            client.request("GET" if body is None else "POST", "/api/chat/" + path,
                           None if body is None else json.dumps(body), headers={"Content-Type": "application/json"})
            response = client.getresponse()
            result = json.loads(response.read())
            assert 200 <= response.status < 300, result
            return result

    def verify_connections(expected):
        # Each probe opens its own TCP connection. The listener must hold
        # the descriptor until the worker has received it, even under bursts.
        with ThreadPoolExecutor(max_workers=6) as pool:
            for row in pool.map(lambda _: request("readiness"), range(120)):
                assert row["runtime_identity"] == expected

    def submit(sid, text):
        return request(f"sessions/{sid}/turns", {"message": text, "client_turn_id": text.replace(" ", "-"),
                                                "delivery": "queue"})["turn_id"]

    def create():
        ref = request("projects")["projects"][0]["project_ref"]
        return request("sessions", {"context_kind": "project", "project_ref": ref, "mode": "new"})["session_id"]

    def completed(sid, tid):
        until(lambda: store.load_turn(sid, tid)["status"] == "completed")

    proc = subprocess.Popen([str(root / "first/scripts/loopx"), "--no-open"],
                            env={**os.environ, chat_rollout.BINDING: binding, "LOOPX_USAGE_PING": "0"})
    try:
        until(lambda: (chat_rollout.directory(binding) / "control").exists() or proc.poll() is not None)
        assert proc.poll() is None
        assert request("readiness")["runtime_identity"] == targets["first"]
        verify_connections(targets["first"])
        chat_rollout.check_roll(binding, proc.pid, targets["second"])
        assert request("readiness")["runtime_identity"] == targets["first"]
        a = create()
        first = submit(a, "wait for steer")
        other = create()
        stop = submit(other, "wait for interrupt")
        until(lambda: all(store.load_turn(sid, tid).get("upstream_turn_id")
                          for sid, tid in [(a, first), (other, stop)]))
        later = submit(a, "later")
        with pytest.raises(RuntimeError):
            chat_rollout.request_roll(binding, proc.pid, targets["broken"])
        assert request("readiness")["runtime_identity"] == targets["first"]
        if late_failure:
            with pytest.raises(RuntimeError):
                chat_rollout.request_roll(binding, proc.pid, targets["second"])
        else:
            chat_rollout.request_roll(binding, proc.pid, targets["second"])
            chat_rollout.check_roll(binding, proc.pid, targets["second"])
        selected = targets["first" if late_failure else "second"]
        assert request("readiness")["runtime_identity"] == selected
        verify_connections(selected)
        b = create()
        assert a != b
        completed(b, submit(b, "peer"))
        if not late_failure:
            # Lose a worker between durable enqueue and starting the reader.
            c = create()
            queued, _ = store.create_queued_turn(c, client_turn_id="saved",
                                                 message="saved", origin="web")
            reserved = create()
            head, _ = store.create_queued_turn(reserved, client_turn_id="reserved",
                                               message="reserved", origin="web")
            assert store.claim_next_queued_turn(reserved)["turn_id"] == head["turn_id"]
            assert not store.queued_turns(reserved)
            victim = create()
            lost = submit(victim, "wait for interrupt")
            until(lambda: store.load_turn(victim, lost).get("upstream_turn_id"))
            (tmp_path / "drop-worker").touch()
            completed(c, queued["turn_id"])
            completed(reserved, head["turn_id"])
            until(lambda: store.load_session(victim)["active_turn_id"] is None)
            assert store.load_turn(victim, lost)["status"] == "failed"

            # Roll again while two different versions each own a live Turn.
            mid = create()
            running = submit(mid, "wait for interrupt")
            until(lambda: store.load_turn(mid, running).get("upstream_turn_id"))
            queued_mid = submit(mid, "after middle")
            selected = targets["third"]
            with pytest.raises(RuntimeError):
                chat_rollout.check_roll(binding, proc.pid, dict(selected, source_revision="wrong"))
            chat_rollout.check_roll(binding, proc.pid, selected)
            assert request("readiness")["runtime_identity"] == targets["second"]
            # Drop the acknowledgement. Reconcile by identity and repeat
            # the same selection without replacing the new owner twice.
            with socket.socket(socket.AF_UNIX) as client:
                client.connect(str(chat_rollout.directory(binding) / "control"))
                chat_rollout.send(client, {"pid": proc.pid, "identity": selected})
            until(lambda: request("readiness")["runtime_identity"] == selected)
            chat_rollout.request_roll(binding, proc.pid, selected)
            with pytest.raises(RuntimeError):
                chat_rollout.request_roll(binding, proc.pid, targets["broken"])
            assert request("readiness")["runtime_identity"] == selected
            fresh = create()
            completed(fresh, submit(fresh, "new work"))
            assert store.load_turn(mid, queued_mid)["status"] == "queued"
            request(f"sessions/{mid}/turns/{running}/interrupt", {})
            completed(mid, queued_mid)
            assert store.load_turn(mid, running)["status"] == "interrupted"
            until(lambda: (root / "second/exited").exists())
            assert not (root / "first/exited").exists()
            assert not (root / "third/exited").exists()
        assert store.load_turn(a, later)["status"] == "queued"
        request(f"sessions/{a}/turns/{first}/steer", {"message": "Continue", "client_ingress_id": "adjust-one"})
        completed(a, first)
        completed(a, later)
        # The second thread is still running on the predecessor. Its writer
        # cannot hold this session's next Turn hostage or lose interruption.
        assert store.load_session(other)["active_turn_id"] == stop
        request(f"sessions/{other}/turns/{stop}/interrupt", {})
        assert store.load_turn(other, stop)["status"] == "interrupted"
        verify_connections(selected)

        def count(name):
            calls = root / name / "calls"
            return sum(json.loads(line).get("method") == "turn/start"
                       for line in calls.read_text().splitlines()) if calls.exists() else 0
        if not late_failure:
            until(lambda: (root / "first/exited").exists())
        assert (count("first"), count("second"), count("third")) == (
            (4, 0, 0) if late_failure else (2, 5, 3))
        assert len([m for m in store.messages(a) if m["role"] == "agent"]) == 2
        assert json.loads((chat_rollout.directory(binding) / "active.json").read_text()) == selected
    finally:
        proc.terminate()
        proc.wait(timeout=10)


def test_managed_poll_defers_only_the_session_still_owned_by_a_peer(ordinary, monkeypatch):
    from loopx.managed_runtime import scheduler as pump
    from loopx.capabilities.native_chat.turn_release import QueueClaimGate
    store, controller, *_ = ordinary
    controller.queue_claims = QueueClaimGate()
    seen = []
    monkeypatch.setattr(store, "list_sessions", lambda: [
        {"session_id": sid, "managed_agent_id": "member", "goal_id": "goal"} for sid in ("old", "peer")])
    monkeypatch.setattr(pump, "_process_managed_session",
                        lambda _, session, **kwargs: seen.append(session["session_id"]))
    with QueueClaimGate().session(store.root, "old") as held:
        assert held
        pump.pump_managed_session_monitors(controller)
        assert seen == ["peer"]
    pump.pump_managed_session_monitors(controller)
    assert seen == ["peer", "old", "peer"]


def test_check_cannot_activate_even_on_an_older_listener(monkeypatch):
    identity = {"release_id": "candidate"}
    with (tempfile.TemporaryDirectory(dir="/tmp") as tmp, socket.socket(socket.AF_UNIX) as server,
          ThreadPoolExecutor(max_workers=1) as pool):
        path = Path(tmp) / "control"
        monkeypatch.setattr(chat_rollout, "directory", lambda binding: Path(tmp))
        server.bind(str(path))
        server.listen(1)
        server.settimeout(5)

        def legacy():
            with server.accept()[0] as client:
                client.settimeout(5)
                request = chat_rollout.receive(client)
                chat_rollout.send(client, {"ready": None})
                return request

        probe = pool.submit(legacy)
        chat_rollout.check_roll("binding", 40, identity)
        assert probe.result() == {"pid": 40, "check_identity": identity}
        roll = pool.submit(legacy)
        with pytest.raises(RuntimeError, match="not activated"):
            chat_rollout.request_roll("binding", 40, identity)
        assert roll.result() == {"pid": 40, "identity": identity}


def test_failed_rollback_keeps_last_good_pin_and_retired_claims(tmp_path, monkeypatch):
    from unittest.mock import Mock

    old, candidate, failed, fresh = (Mock() for _ in range(4))
    old.identity = {"release_id": "first"}
    old.process.poll.return_value = fresh.process.poll.return_value = None
    old.command.return_value = {"background_stopped": True, "owned": [], "wake": [], "busy": False}
    candidate.command.side_effect = EOFError
    failed.command.side_effect = ConnectionError
    launch = Mock(side_effect=[old, candidate, failed, fresh])
    monkeypatch.setattr(chat_rollout, "_Generation", launch)
    pin = tmp_path / "active.json"
    listener = chat_rollout._Listener(tmp_path, [], pin, old.identity)
    with pytest.raises(ConnectionError):
        listener.switch({"release_id": "second"})
    assert json.loads(pin.read_text()) == old.identity
    candidate.close.assert_called_once()
    failed.close.assert_called_once()

    # The retired process is still alive but has released its last Session.
    # A census must not promote it back to accepting new connections.
    listener.advance()
    assert listener.active is fresh
    assert launch.call_args.args[1] == old.identity
    fresh.command.assert_called_once_with(b"A")
    listener.advance()
    old.close.assert_called_once()


@pytest.mark.parametrize("draining", [False, True])
def test_connection_reaches_a_live_worker_before_the_next_tick(tmp_path, monkeypatch, draining):
    from threading import Event
    from unittest.mock import Mock

    factory = Mock()
    old, fresh = Mock(), Mock()

    starting, resume = Event(), Event()

    def launch(*args):
        if factory.call_count == 1:
            return old
        starting.set()
        assert resume.wait(10)
        return fresh

    factory.side_effect = launch
    monkeypatch.setattr(chat_rollout, "_Generation", factory)
    listener = chat_rollout._Listener(tmp_path, [], tmp_path / "pin", {"release_id": "active"})
    old.process.poll.return_value = 1
    fresh.process.poll.return_value = None
    if draining:
        peer = Mock()
        peer.command.return_value = {"owned": ["pending"], "wake": [], "busy": True}
        listener.draining[peer] = {"pending"}

    def connect(path=b"readiness"):
        client, server = socket.socketpair()
        with client:
            client.sendall(b"GET /api/chat/" + path + b" HTTP/1.1\r\n\r\n")
            listener.route(server)

    # Several accepts may beat the supervisor's periodic liveness check.
    with ThreadPoolExecutor(max_workers=5) as pool:
        futures = [pool.submit(connect) for _ in range(4)]
        try:
            assert starting.wait(5)
            if draining:
                pool.submit(connect, b"sessions/pending").result(timeout=3)
                peer.dispatch.assert_called_once()
            fresh.dispatch.assert_not_called()
        finally:
            resume.set()
        for future in futures:
            future.result()
    old.dispatch.assert_not_called()
    old.close.assert_called_once_with()
    fresh.command.assert_called_once_with(b"F" if draining else b"I")
    assert fresh.dispatch.call_count == 4
    assert factory.call_count == 2

    # Once descriptor transfer starts the worker may have accepted the request.
    fresh.dispatch.side_effect = ConnectionError("acknowledgement lost")
    with pytest.raises(ConnectionError):
        connect()
    assert fresh.dispatch.call_count == 5
    assert factory.call_count == 2


@pytest.mark.parametrize("initial", [0.005, 0.0002])
def test_chat_worker_yields_to_interactive_reads_and_restores_on_failed_start(initial):
    from types import SimpleNamespace
    from loopx.hosts import chat_generation

    def failed_start():
        assert sys.getswitchinterval() == pytest.approx(min(initial, 0.0005))
        raise RuntimeError("startup interrupted")

    previous = sys.getswitchinterval()
    try:
        sys.setswitchinterval(initial)
        control, worker = socket.socketpair()
        with control, worker:
            control.sendall(b"A")
            server = SimpleNamespace(runtime_controller=None, runtime_identity={})
            with pytest.raises(RuntimeError, match="startup interrupted"):
                chat_generation.serve_generation(server, worker.detach(), failed_start)
            assert chat_generation.receive(control)["protocol"] == 1
        assert sys.getswitchinterval() == pytest.approx(initial)
    finally:
        sys.setswitchinterval(previous)


@pytest.mark.parametrize("start", [b"I", b"F"])
def test_retirement_waits_for_unvisited_queue_without_blocking_control(monkeypatch, start):
    from queue import SimpleQueue
    from threading import Event, Lock
    from types import SimpleNamespace
    from loopx.hosts import chat_generation as generation

    scanning, release = Event(), Event()
    hints = SimpleQueue()
    controller = SimpleNamespace(
        lock=Lock(), queue_claims=None, turn_done_events={}, session_queue_threads={},
        retire_session_queues=lambda: hints,
    )
    server = SimpleNamespace(
        runtime_controller=controller, runtime_identity={},
        chat_store=SimpleNamespace(_recover_turn_completions=lambda: None),
        background_services=SimpleNamespace(supervise=lambda: None),
    )

    def recover(_):
        scanning.set()
        assert release.wait(10)
        hints.put("late")

    monkeypatch.setattr(generation, "_recover_queues", recover)
    monkeypatch.setattr(generation, "_stop_background", lambda _, stopped: stopped.set())
    control, worker = socket.socketpair()
    control.settimeout(5)

    def command(code):
        control.sendall(code)
        return generation.receive(control)

    with ThreadPoolExecutor(max_workers=1) as pool, control, worker:
        run = pool.submit(generation.serve_generation, server, worker.detach(), lambda: None)
        try:
            assert generation.receive(control)["protocol"] == 1
            command(start)
            assert scanning.wait(5)
            # An in-flight callback can hold the controller lock while
            # stopping. The listener must still be able to route connections.
            with controller.lock:
                command(b"D")
                until(lambda: command(b"S")["background_stopped"])
            state = command(b"R")
            assert state["owned"] == state["wake"] == []
            assert state["busy"]
            release.set()
            wakes = []

            def drained():
                state = command(b"S")
                wakes.extend(state["wake"])
                return not state["busy"]

            until(drained)
            assert wakes == ["late"]
            assert command(b"S")["wake"] == []
        finally:
            release.set()
            control.shutdown(socket.SHUT_RDWR)
        run.result(timeout=5)
