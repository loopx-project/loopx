"""Workbench stdio RPC owns one shared-host handle per adapter connection."""

import json
import socket
import threading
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
        call.close_session("owned-handle"),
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
    client.close_session.assert_called_once_with("owned-handle")


def test_a_mismatched_resumed_native_id_never_becomes_the_pipe_session(client):
    with connection(client) as stream:
        send(stream, 1, "open", resume="another-native-thread", **OPEN)
        assert "error" in reply(stream, 1)
        client.close_session.assert_called_once_with("owned-handle")
        send(stream, 2, "status")
        assert "error" in reply(stream, 2)
        send(stream, 3, "prompt", input="Continue")
        assert "error" in reply(stream, 3)
    client.session_telemetry.assert_not_called()
    client.prompt_stream.assert_not_called()
    client.close_session.assert_called_once_with("owned-handle")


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
        == [call("owned-handle", status_only=True)] * 2
    )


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
