"""Packaged Workbench and SQLite Core preserve the explicitly selected original session."""

from contextlib import contextmanager
import importlib
import json
from pathlib import Path
import subprocess
import sys
import threading
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from loopx.chat_server import ChatHTTPServer, ChatRequestHandler

ROOT = Path(__file__).resolve().parents[5]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT)]
host = importlib.import_module("test_native_steward_turn_host")
steward = host.steward


@contextmanager
def packaged_daemon(core, directory, registry, workspace):
    command = [
        "node",
        str(Path(__file__).with_suffix(".mjs")),
        core,
        str(directory),
        str(registry),
        sys.executable,
        str(ROOT),
        str(workspace),
    ]
    with subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
    ) as process:
        try:
            address = json.loads(process.stdout.readline())

            def request(path, body=None, status=200):
                data = None if body is None else json.dumps(body).encode()
                headers = {
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {address['token']}",
                }
                try:
                    response = urlopen(
                        Request(address["base"] + path, data=data, headers=headers),
                        timeout=30,
                    )
                except HTTPError as error:
                    response = error
                with response:
                    result = json.load(response)
                    assert response.status == status, (path, response.status, result)
                    return result

            yield request
        finally:
            process.stdin.close()
            assert process.wait(timeout=20) == 0


def host_lifecycle(capture, offset):
    records = map(json.loads, capture.read_bytes()[offset:].splitlines())
    return [
        (row["method"], row["params"].get("threadId"))
        for row in records
        if row.get("method") in {"thread/start", "thread/resume", "turn/start"}
    ]


def test_join_and_explicit_original_session(steward, tmp_path, monkeypatch):
    _, first, actor, todo, _, capture = host.managed_fixture(
        steward, tmp_path, monkeypatch, "sqlite"
    )
    store, runtime = steward[:2]
    sid = first["session_id"]
    original = store.load_session(sid)
    upstream = original["upstream_thread_id"]
    workspace = original["managed_workspace_path"]
    assert upstream and actor["agent_id"] != original["agent_id"]

    # Two independent histories under the same registration and executor.
    sibling = store.create_session(
        **{
            key: original[key]
            for key in (
                "goal_id",
                "managed_agent_id",
                "channel_id",
                "agent_id",
                "adapter_kind",
                "managed_workspace_path",
            )
        },
        goal_instance_id=original.get("goal_instance_id"),
        upstream_thread_id="sibling-thread",
    )["session_id"]
    store.append_message(sibling, role="agent", text="Independent conversation")
    # Retain a separate synthetic native transcript for each upstream thread.
    # Record turns against the thread actually resumed by the host process.
    sibling_upstream = store.load_session(sibling)["upstream_thread_id"]
    transcripts = tmp_path / "native-transcripts.json"
    seeds = {upstream: ["original observation"], sibling_upstream: ["independent observation"]}
    assert len(seeds) == 2
    transcripts.write_text(json.dumps(seeds))
    fake = Path(runtime.codex_bin)
    source = fake.read_text().replace('"durable-thread"', 'active_thread')
    source = source.replace('    if method == "initialize":', f"""
    if method == "thread/resume":
        active_thread = request["params"]["threadId"]
    elif method == "thread/start":
        active_thread = "unexpected-new-thread"
    elif method == "turn/start":
        from pathlib import Path
        transcripts = Path({str(transcripts)!r})
        history = json.loads(transcripts.read_text())
        history[active_thread].append(request["params"]["threadId"])
        transcripts.write_text(json.dumps(history))
    if method == "initialize":""")
    fake.write_text(source)
    expected_execution = [("thread/resume", upstream), ("turn/start", upstream)]
    history = store.messages(sibling)
    sessions = "/api/loopx/api/chat/sessions"
    directory = (
        sessions
        + "?"
        + urlencode(
            {"goal_id": actor["goal_id"], "managed_agent_id": actor["agent_id"]}
        )
    )
    native = f"{sessions}/{sid}/native-turn"
    body = {
        "agent_id": actor["agent_id"],
        "todo_id": todo,
        "operation_id": "selected-original",
    }

    with ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler) as server:
        server.runtime_controller, server.chat_store, server.verbose = (
            runtime,
            store,
            False,
        )
        server.registry_path, server.selected_goal_id = (
            runtime.registry_path,
            actor["goal_id"],
        )
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        args = (
            f"http://127.0.0.1:{server.server_port}",
            tmp_path / "daemon",
            runtime.registry_path,
            workspace,
        )
        try:
            with packaged_daemon(*args) as request:
                before = capture.stat().st_size
                listed = request(directory)
                candidates = {row["session_id"] for row in listed["sessions"]}
                assert listed["goal_instance_id"] == actor["goal_instance_id"]
                assert {sid, sibling} <= candidates
                joined = request(
                    "/api/loopx/launch/join",
                    {
                        "agent": "claude",
                        "goalId": actor["goal_id"],
                        "permission": "read_only",
                    },
                )
                assert "turnId" not in joined and joined["threadId"] not in candidates
                assert {
                    row["session_id"] for row in request(directory)["sessions"]
                } == candidates
                assert host_lifecycle(capture, before) == []

                chat = request(
                    f"{sessions}/{sid}/turns",
                    {
                        "message": "Read the observation.",
                        "client_turn_id": "foreground",
                    },
                    202,
                )
                assert (
                    chat["created"]
                    and host.finish(runtime, chat)["status"] == "completed"
                )
                assert host_lifecycle(capture, before) == expected_execution

                before = capture.stat().st_size
                # Exercise managed cold resume independently of the foreground adapter.
                if sid in runtime.adapters:
                    runtime.adapters.pop(sid).close_session()
                accepted = request(native, body, 202)
                assert accepted["created"]
                turn = host.finish(runtime, accepted["turn"])
                result = turn["response"]["native_loopx"]
                assert (
                    result["status"] == "committed"
                    and result["validation"]["status"] == "passed"
                )
                assert host_lifecycle(capture, before) == expected_execution

            before = capture.stat().st_size
            with packaged_daemon(*args) as request:
                observed = request(
                    native + "?" + urlencode({"operation_id": body["operation_id"]})
                )["turn"]
                assert (
                    observed["turn_id"] == turn["turn_id"]
                    and observed["status"] == "completed"
                )
                replay = request(native, body, 202)
                assert (
                    not replay["created"]
                    and replay["turn"]["turn_id"] == turn["turn_id"]
                )
                assert host_lifecycle(capture, before) == []
            assert store.messages(sibling) == history
            assert json.loads(transcripts.read_text()) == {
                upstream: [*seeds[upstream], upstream, upstream],
                sibling_upstream: seeds[sibling_upstream],
            }
        finally:
            server.shutdown()
            worker.join()
