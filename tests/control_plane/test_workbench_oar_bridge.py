"""Workbench stdio RPC owns one shared-host handle per adapter connection."""

import json
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from unittest.mock import Mock, call

import pytest

from loopx.hosts.oar_client import OarSessionClient
from loopx.hosts.workbench_oar import serve

OPEN = {"runtimeId": "grok", "permissionMode": "unrestricted_explicit", "env": {}}


@pytest.fixture
def client():
    host = Mock(spec=OarSessionClient)
    host.open_session.return_value = {
        "session_key": "owned-handle",
        "native_session_id": "native-thread",
        "capabilities": {},
    }
    return host


@contextmanager
def connection(client):
    workbench, bridge = socket.socketpair()
    workbench.settimeout(5)
    with (
        workbench,
        bridge,
        workbench.makefile("rw", encoding="utf-8") as stream,
        bridge.makefile("r", encoding="utf-8") as reader,
        bridge.makefile("w", encoding="utf-8") as writer,
    ):
        worker = threading.Thread(
            target=serve, args=(client, reader, writer), daemon=True
        )
        worker.start()
        try:
            yield stream
        finally:
            workbench.shutdown(socket.SHUT_WR)
            worker.join(timeout=5)
            assert not worker.is_alive(), "bridge did not exit on EOF"


def send(stream, request_id, method, **params):
    stream.write(
        json.dumps(
            {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
        )
        + "\n"
    )
    stream.flush()


def reply(stream, request_id):
    frame = json.loads(stream.readline())
    assert (frame["jsonrpc"], frame["id"]) == ("2.0", request_id)
    return frame


def test_eof_releases_only_the_handle_owned_by_the_pipe(client):
    with connection(client) as stream:
        send(stream, 1, "open", **OPEN)
        assert reply(stream, 1)["result"] == {
            "native_session_id": "native-thread",
            "capabilities": {},
        }
    assert client.method_calls == [
        call.open_session({**OPEN, "workbenchEnvironment": True}),
        call.close_session("owned-handle", existing_host_only=True, timeout=30.0),
        call.close_transport(),
    ]


@pytest.mark.parametrize("key_field", ["sessionKey", "session_key"])
def test_open_and_prompt_cannot_select_a_foreign_handle(client, key_field):
    foreign = {key_field: "some-other-handle"}
    with connection(client) as stream:
        send(stream, 1, "open", **OPEN, **foreign)
        assert "error" in reply(stream, 1)
        client.open_session.assert_not_called()
        send(stream, 2, "open", **OPEN)
        assert "result" in reply(stream, 2)
        send(stream, 3, "prompt", input="Continue", **foreign)
        assert "error" in reply(stream, 3)
        client.prompt_stream.assert_not_called()
    client.close_session.assert_called_once_with("owned-handle", existing_host_only=True, timeout=30.0)


def test_a_mismatched_resumed_native_id_never_becomes_the_pipe_session(client):
    with connection(client) as stream:
        send(stream, 1, "open", resume="another-native-thread", **OPEN)
        assert "error" in reply(stream, 1)
        client.close_session.assert_called_once_with("owned-handle", existing_host_only=True, timeout=30.0)
        send(stream, 2, "status")
        assert "error" in reply(stream, 2)
        send(stream, 3, "prompt", input="Continue")
        assert "error" in reply(stream, 3)
    client.session_telemetry.assert_not_called()
    client.prompt_stream.assert_not_called()
    client.close_session.assert_called_once_with("owned-handle", existing_host_only=True, timeout=30.0)


def test_status_is_projected_from_the_owned_handle_and_rejects_a_sibling_reading(
    client,
):
    telemetry = {
        "session_key": "owned-handle",
        "status": {"kind": "running", "phase": {"tool": "private-tool"}},
        "context_usage": {"percent": 0},
        "model": "native-reported",
        "effort": "high",
        "persistence": {"degraded": True, "failed_record_count": 2,
                        "failed_record_seqs": [12, 13], "last_error": "private storage details"},
        "raw": "private trace",
    }
    client.session_telemetry.side_effect = [
        telemetry,
        {**telemetry, "session_key": "sibling-handle"},
    ]
    with connection(client) as stream:
        send(stream, 1, "open", **OPEN)
        assert "result" in reply(stream, 1)
        send(stream, 2, "status")
        assert reply(stream, 2)["result"] == {
            "kind": "running",
            "phase": "tool",
            "context_percent": 0,
            "model": "native-reported",
            "effort": "high",
            "persistence_degraded": True,
            "failed_record_count": 2,
        }
        send(stream, 3, "status")
        frame = reply(stream, 3)
        assert "error" in frame and "result" not in frame
        assert "sibling-handle" not in json.dumps(frame)
    assert (
        client.session_telemetry.call_args_list
        == [call("owned-handle", status_only=True, timeout=5.0)] * 2
    )


def test_slow_status_does_not_hold_stop_behind_a_read(client):
    reading, sent, release_status, finish_prompt = (threading.Event() for _ in range(4))

    def telemetry(*args, **kwargs):
        reading.set()
        assert release_status.wait(5)
        return {"session_key": "owned-handle", "status": {"kind": "running"}}

    def prompt_stream(params, *, launch_guard, **kwargs):
        with launch_guard():
            sent.set()
        assert finish_prompt.wait(5)
        return {"kind": "interrupted"}

    client.session_telemetry.side_effect = telemetry
    client.prompt_stream.side_effect = prompt_stream
    client.abort.return_value = {"outcome": {"kind": "accepted"}}
    with connection(client) as stream:
        send(stream, 1, "open", **OPEN)
        assert "result" in reply(stream, 1)
        send(stream, 2, "prompt", input="Continue")
        assert sent.wait(2)
        send(stream, 3, "status")
        assert reading.wait(2)
        try:
            send(stream, 4, "abort")
            send(stream, 5, "status")
            assert reply(stream, 4)["result"] == {"outcome": {"kind": "accepted"}}
            assert client.abort.call_args.kwargs["timeout"] > 0
        finally:
            release_status.set()
            finish_prompt.set()
        frames = [json.loads(stream.readline()) for _ in range(3)]
        assert {frame["id"] for frame in frames} == {2, 3, 5}
        for frame in frames:
            assert "result" in frame


def test_cancel_before_prompt_dispatch_sends_no_prompt_or_abort_to_the_shared_host(
    client,
):
    ready = threading.Event()
    try_dispatch = threading.Event()
    sent = []

    def prompt_stream(params, *, launch_guard, **_kwargs):
        ready.set()
        assert try_dispatch.wait(timeout=5)
        with launch_guard():
            sent.append(params)
        return {"kind": "ended"}

    client.prompt_stream.side_effect = prompt_stream
    with connection(client) as stream:
        send(stream, 1, "open", **OPEN)
        assert "result" in reply(stream, 1)
        send(stream, 2, "prompt", input="Continue")
        assert ready.wait(timeout=5)
        try:
            send(stream, 3, "abort")
            assert reply(stream, 3)["result"] == {"outcome": {"kind": "accepted"}}
        finally:
            try_dispatch.set()
        assert reply(stream, 2)["result"] == {
            "kind": "interrupted",
            "native_session_id": "native-thread",
            "outcome": {"kind": "aborted"},
        }
    assert sent == []
    client.abort.assert_not_called()


def test_late_workbench_abort_preserves_another_clients_turn(tmp_path, monkeypatch):
    owner = OarSessionClient(runtime_dir=tmp_path / "oar", allow_scripted_runtime=True)
    other = OarSessionClient(runtime_dir=tmp_path / "oar", allow_scripted_runtime=True)
    open_session = owner.open_session
    prompt_stream = owner.prompt_stream
    settled, deliver_reply = threading.Event(), threading.Event()

    def open_with_fixture(params):
        return open_session({**params, "scriptedTurns": [
            {"text": "first"}, {"delayMs": 600, "text": "second"},
        ]})

    def delay_settled_reply(*args, **kwargs):
        result = prompt_stream(*args, **kwargs)
        settled.set()
        assert deliver_reply.wait(5)
        return result

    def reply_after_events(stream, request_id):
        while True:
            frame = json.loads(stream.readline())
            if frame.get("method") != "event":
                assert frame["id"] == request_id
                return frame["result"]

    monkeypatch.setattr(owner, "open_session", open_with_fixture)
    monkeypatch.setattr(owner, "prompt_stream", delay_settled_reply)
    try:
        with connection(owner) as stream, ThreadPoolExecutor(max_workers=1) as pool:
            send(stream, 1, "open", **{**OPEN, "runtimeId": "scripted", "cwd": str(tmp_path)})
            assert "result" in reply(stream, 1)
            key = other.list_sessions()["sessions"][0]["session_key"]
            send(stream, 2, "prompt", input="first")
            assert settled.wait(5)
            try:
                second = pool.submit(other.prompt_stream, {"sessionKey": key, "input": "second"})
                deadline = time.monotonic() + 3
                while other.session_telemetry(key)["status"]["kind"] != "running":
                    assert time.monotonic() < deadline
                    time.sleep(.01)
                send(stream, 3, "abort")
                outcome = reply_after_events(stream, 3)["outcome"]
                assert second.result(timeout=3)["outcome"]["kind"] == "completed"
                assert outcome["code"] == "no_active_turn"
            finally:
                deliver_reply.set()
            assert reply_after_events(stream, 2)["text"] == "first"
    finally:
        deliver_reply.set()
        other.shutdown()
        other.close_transport()


def test_workbench_disconnect_after_host_loss_does_not_restart_it(tmp_path, monkeypatch):
    owner = OarSessionClient(runtime_dir=tmp_path / "oar", allow_scripted_runtime=True)
    other = OarSessionClient(runtime_dir=tmp_path / "oar", allow_scripted_runtime=True)
    try:
        with connection(owner) as stream:
            send(stream, 1, "open", **{**OPEN, "runtimeId": "scripted", "cwd": str(tmp_path)})
            assert "result" in reply(stream, 1)
            other.shutdown()
            restart = Mock(side_effect=AssertionError("cleanup must stay on its original host"))
            monkeypatch.setattr(owner, "_ensure_daemon", restart)
        restart.assert_not_called()
    finally:
        owner.close_transport()
        other.close_transport()
