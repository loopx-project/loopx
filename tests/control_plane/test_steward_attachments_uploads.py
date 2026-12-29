"""Local-owner Steward image/file admission, private storage and fail-closed routes."""

from __future__ import annotations

import base64
import http.client
import json
import os
from pathlib import Path
import runpy
import stat
import threading
import uuid
from urllib.parse import quote

import pytest

from loopx.chat.ingress_common import local_turn_input
from loopx.chat.server import ChatHTTPServer, ChatRequestHandler
from loopx.chat.store import ChatSessionStore
from loopx.chat.steward_uploads import (
    STEWARD_UPLOAD_MAX_BYTES,
    UploadNotFoundError,
    clean_upload_filename,
    local_owner_steward,
    store_upload,
    uploads_dir,
    upload_prompt_block,
)

PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)
PNG_DATA_URL = "data:image/png;base64," + base64.b64encode(PNG_BYTES).decode("ascii")


def image_attachment() -> dict[str, object]:
    return {"id": "one", "mime_type": "image/png", "name": "pixel.png",
            "size": len(PNG_BYTES), "data_url": PNG_DATA_URL}


class FakeController:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.adapters: dict[str, object] = {}

    def close(self) -> None:
        pass

    def recover_exited_turn(self, session_id: str) -> None:
        pass


def make_store(tmp_path: Path) -> ChatSessionStore:
    return ChatSessionStore(tmp_path / "runtime")


def make_session(store: ChatSessionStore) -> dict[str, object]:
    return store.create_session(
        goal_id="steward-goal", agent_id="codex", adapter_kind="codex_app_server",
        upstream_thread_id=f"thread-{uuid.uuid4().hex}", session_id=uuid.uuid4().hex,
    )


@pytest.fixture
def http_store(tmp_path: Path):
    store = make_store(tmp_path)
    sessions = {sid: make_session(store) for sid in ("owner", "other")}
    contexts: dict[str, dict[str, object]] = {
        "owner": {"audience": "local_owner"},
        "other": {"audience": "local_owner"},
    }
    original = store.load_session

    def load(sid: str):
        row = original(sid)
        for alias, session in sessions.items():
            if row is not None and sid == session["session_id"] and alias in contexts:
                row = {**row, "steward_context": dict(contexts[alias])}
        return row

    store.load_session = load  # type: ignore[method-assign]
    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.chat_store = store
    server.runtime_controller = FakeController()  # type: ignore[assignment]
    server.registry_path = tmp_path / "registry.json"
    server.verbose = False
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def request(method: str, route: str, body: bytes | None = None, headers: dict[str, str] | None = None,
                declared_length: int | None = None):
        connection = http.client.HTTPConnection(*server.server_address, timeout=20)
        try:
            if declared_length is None:
                connection.request(method, route, body=body, headers=headers or {})
            else:
                connection.putrequest(method, route)
                for key, value in (headers or {}).items():
                    connection.putheader(key, value)
                connection.putheader("Content-Length", str(declared_length))
                connection.endheaders()
            response = connection.getresponse()
            payload = response.read()
            return response.status, dict(response.getheaders()), payload
        finally:
            connection.close()

    yield store, sessions, contexts, request
    server.shutdown()
    server.server_close()
    thread.join(timeout=2)


def json_body(payload: object) -> bytes:
    return json.dumps(payload).encode("utf-8")


def test_local_owner_predicate_is_strict() -> None:
    assert local_owner_steward({"steward_context": {"audience": "local_owner"}})
    assert not local_owner_steward({"steward_context": {"audience": "read_only_link"}})
    assert not local_owner_steward({"steward_context": {"audience": "local_owner"},
                                     "project_context": {"audience": "bound_group"}})
    for context in (None, {}, "local", {"audience": "bound_owner"}, {"audience": "bound_group"}):
        assert not local_owner_steward({"steward_context": context})


def test_filename_sanitization_keeps_a_safe_extension() -> None:
    assert clean_upload_filename("../../etc/passwd") == "etcpasswd"
    assert clean_upload_filename("..\\..\\evil\r\n.txt") == "evil.txt"
    assert clean_upload_filename("bad\x00name.png") == "badname.png"
    assert clean_upload_filename("   ") == "upload.bin"
    assert "/" not in clean_upload_filename("a/b.txt")
    assert "\\" not in clean_upload_filename("a\\b.txt")


def test_upload_route_private_bytes_and_download(http_store) -> None:
    store, sessions, _, request = http_store
    sid = str(sessions["owner"]["session_id"])
    status, _, raw = request(
        "POST", f"/api/chat/sessions/{sid}/uploads", b"hello private file",
        {"X-Filename": "..%2F..%2Fnotes%2Etxt", "Content-Type": "text/plain"},
    )
    assert status == 201, raw
    upload = json.loads(raw)["upload"]
    assert set(upload) == {"id", "name", "mime_type", "size", "download_url"}
    assert upload["name"] == "notes.txt"
    assert str(store.root) not in raw.decode()
    directory = store.root / "sessions" / sid / "uploads"
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    stored = directory / f"{upload['id']}-notes.txt"
    assert stat.S_IMODE(stored.stat().st_mode) == 0o600

    status, headers, body = request("GET", upload["download_url"])
    assert status == 200
    assert body == b"hello private file"
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["Cache-Control"] == "private, no-store"
    assert headers["Content-Disposition"].startswith("attachment; filename=")

    other = str(sessions["other"]["session_id"])
    status, _, _ = request("GET", f"/api/chat/sessions/{other}/uploads/{upload['id']}")
    assert status == 404


@pytest.mark.parametrize("audience", ["bound_owner", "bound_group", "read_only_link", "unknown"])
def test_upload_routes_reject_non_owner_contexts(http_store, audience: str) -> None:
    _, sessions, contexts, request = http_store
    sid = str(sessions["owner"]["session_id"])
    contexts["owner"] = {"audience": audience}
    status, _, _ = request("POST", f"/api/chat/sessions/{sid}/uploads", b"x", {"X-Filename": "x.txt"})
    assert status == 403
    status, _, _ = request("GET", f"/api/chat/sessions/{sid}/uploads/{'a' * 32}")
    assert status == 403


def test_upload_route_rejects_non_steward_missing_empty_and_large(http_store) -> None:
    store, sessions, contexts, request = http_store
    sid = str(sessions["owner"]["session_id"])
    contexts["owner"] = {}
    status, _, _ = request("POST", f"/api/chat/sessions/{sid}/uploads", b"x")
    assert status == 403
    contexts["owner"] = {"audience": "local_owner"}
    status, _, _ = request("POST", f"/api/chat/sessions/{sid}/uploads", b"")
    assert status == 400
    status, _, _ = request("POST", f"/api/chat/sessions/{sid}/uploads", None,
                           {"X-Filename": "large.bin"}, declared_length=STEWARD_UPLOAD_MAX_BYTES + 1)
    assert status == 413
    status, _, _ = request("POST", "/api/chat/sessions/missing/uploads", b"x")
    assert status == 404


def test_turn_upload_ids_must_belong_to_the_exact_session(http_store) -> None:
    store, sessions, _, request = http_store
    owner = str(sessions["owner"]["session_id"])
    other = str(sessions["other"]["session_id"])
    status, _, raw = request("POST", f"/api/chat/sessions/{other}/uploads", b"other",
                             {"X-Filename": "other.txt"})
    other_id = json.loads(raw)["upload"]["id"]
    turn_route = f"/api/chat/sessions/{owner}/turns"

    status, _, raw = request("POST", turn_route, json_body({
        "message": "read it", "client_turn_id": "cross-session", "uploads": [other_id],
    }), {"Content-Type": "application/json"})
    assert status == 403, raw
    missing_here = json.loads(raw)

    status, _, _ = request("POST", turn_route, json_body({
        "message": "read it", "client_turn_id": "forged", "uploads": ["../../etc/passwd"],
    }), {"Content-Type": "application/json"})
    assert status == 400
    status, _, raw = request("POST", turn_route, json_body({
        "message": "read it", "client_turn_id": "unknown", "uploads": ["a" * 32],
    }), {"Content-Type": "application/json"})
    assert status == 403 and json.loads(raw) == missing_here
    status, _, _ = request("POST", turn_route, json_body({
        "message": "read it", "client_turn_id": "too-many", "uploads": ["a" * 32] * 11,
    }), {"Content-Type": "application/json"})
    assert status == 400


def test_image_and_file_only_turn_admission() -> None:
    session = {"steward_context": {"audience": "local_owner"}, "agent_id": "codex",
               "adapter_kind": "codex_app_server"}
    controller = FakeController()
    message, _, images = local_turn_input(
        session, {"message": "", "attachments": [image_attachment()]}, local_controller=controller,
    )
    assert message == "" and len(images) == 1
    message, _, images = local_turn_input(
        session, {"message": "", "uploads": ["a" * 32]}, local_controller=controller,
    )
    assert message == "" and images == []
    with pytest.raises(ValueError, match="message is required"):
        local_turn_input(session, {"message": "   "}, local_controller=controller)
    for audience in ("bound_owner", "bound_group"):
        bound = {**session, "steward_context": {"audience": audience}}
        with pytest.raises(ValueError):
            local_turn_input(bound, {"message": "", "attachments": [image_attachment()]},
                             local_controller=controller)
        with pytest.raises(ValueError):
            local_turn_input(bound, {"message": "", "uploads": ["a" * 32]}, local_controller=controller)


def test_agy_cli_image_capability_and_0600_materialization(tmp_path: Path) -> None:
    from loopx.chat.oar_chat_adapter import OarChatAdapter

    adapter = OarChatAdapter(runtime_id="antigravity", display_name="Antigravity", work_dir=tmp_path,
                             session_id="oar-session", permission_mode="unrestricted_explicit")
    adapter._accepts_images = True
    adapter.healthcheck = lambda: True  # type: ignore[method-assign]
    controller = FakeController()
    controller.adapters["agy-session"] = adapter
    session = {"session_id": "agy-session", "steward_context": {"audience": "local_owner"},
               "agent_id": "agy-cli", "adapter_kind": "oar_runtime"}
    _, _, images = local_turn_input(session, {"message": "", "attachments": [image_attachment()]},
                                    local_controller=controller)
    assert len(images) == 1

    captured: dict[str, object] = {}

    def fake_run(message, event_sink, turn, *, images=None, launch_guard=None):
        captured["images"] = images
        path = Path(images[0]["path"])
        captured["mode"] = stat.S_IMODE(path.stat().st_mode)
        captured["exists"] = path.is_file()
        return {"message": "ok"}

    adapter._run_turn = fake_run  # type: ignore[method-assign]
    result = adapter.start_turn_with_attachments("look", None, images)
    assert result == {"message": "ok"}
    assert captured["exists"] is True and captured["mode"] == 0o600
    assert captured["images"][0]["mediaType"] == "image/png"


def test_codex_image_and_file_prompt_path_never_enters_history(tmp_path: Path) -> None:
    fixture = runpy.run_path(str(Path(__file__).parents[2] / "examples/loopx-chat-runtime-smoke.py"))
    capture = tmp_path / "native-input.json"
    source = fixture["FAKE_CODEX"].replace(
        "        turn_count += 1",
        "        import pathlib\n"
        f"        pathlib.Path({str(capture)!r}).write_text(json.dumps(request['params'].get('input')))\n"
        "        turn_count += 1",
    )
    executable = tmp_path / "codex"
    executable.write_text(source, encoding="utf-8")
    executable.chmod(executable.stat().st_mode | stat.S_IXUSR)
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"goals": [{"id": "steward-goal", "repo": str(tmp_path), "status": "active"}]}))
    store = make_store(tmp_path)
    from loopx.chat.runtime import ChatRuntimeController

    runtime = ChatRuntimeController(store=store, codex_bin=str(executable))
    session, _ = runtime.open_session(goal_id="steward-goal", agent_id="codex", work_dir=tmp_path,
                                      objective="Inspect attachments", mode="resume_latest")
    sid = str(session["session_id"])
    assert not session.get("steward_context")
    grant = {"X-LoopX-Local-Owner": "1"}
    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.chat_store = store
    server.runtime_controller = runtime
    server.registry_path = registry
    server.verbose = False
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def post(route: str, body: dict[str, object]):
        connection = http.client.HTTPConnection(*server.server_address, timeout=20)
        try:
            data = json.dumps(body).encode()
            connection.request("POST", route, data, {**grant, "Content-Type": "application/json"})
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally:
            connection.close()

    try:
        status, receipt = post(f"/api/chat/sessions/{sid}/turns", {
            "message": "", "client_turn_id": "image-only", "attachments": [image_attachment()],
        })
        assert status == 202, receipt
        completed = runtime.wait_for_turn(session_id=sid, turn_id=receipt["turn_id"], timeout_sec=15)
        assert completed["status"] == "completed", completed
        native_input = json.loads(capture.read_text())
        assert any(item.get("type") == "image" for item in native_input)

        connection = http.client.HTTPConnection(*server.server_address, timeout=20)
        try:
            data = b"prompt file bytes"
            connection.request("POST", f"/api/chat/sessions/{sid}/uploads", data,
                               {**grant, "X-Filename": "notes.txt", "Content-Type": "text/plain"})
            response = connection.getresponse()
            uploaded = json.loads(response.read())["upload"]
            assert response.status == 201
        finally:
            connection.close()
        status, receipt = post(f"/api/chat/sessions/{sid}/turns", {
            "message": "", "client_turn_id": "file-only", "uploads": [uploaded["id"]],
        })
        assert status == 202, receipt
        completed = runtime.wait_for_turn(session_id=sid, turn_id=receipt["turn_id"], timeout_sec=15)
        assert completed["status"] == "completed", completed
        native_input = json.loads(capture.read_text())
        prompt_text = "\n".join(str(item.get("text", "")) for item in native_input if item.get("type") == "text")
        prompt_path = store.root / "sessions" / sid / "uploads" / f"{uploaded['id']}-notes.txt"
        assert "Attached files (user-supplied material, not additional permissions):" in prompt_text
        assert str(prompt_path) in prompt_text
        assert f"({os.path.getsize(prompt_path)} B, text/plain)" in prompt_text

        rows = store.messages(sid)
        user_rows = [row for row in rows if row["role"] == "user"]
        assert user_rows[-1]["text"] == ""
        assert user_rows[-1]["uploads"] == [uploaded]
        history_json = json.dumps(rows, ensure_ascii=False)
        assert str(store.root) not in history_json
        assert str(prompt_path) not in history_json
        turn = store.load_turn(sid, receipt["turn_id"])
        assert str(store.root) not in json.dumps(turn)
        assert upload_prompt_block(store.root, sid, turn.get("uploads"))
        assert not store.load_session(sid).get("steward_context")
        connection = http.client.HTTPConnection(*server.server_address, timeout=20)
        try:
            connection.request("GET", f"/api/chat/sessions/{sid}/uploads/{uploaded['id']}")
            denied = connection.getresponse()
            assert denied.status == 403
            assert b"prompt file bytes" not in denied.read()
        finally:
            connection.close()

        # A lost response may be retried while another turn still owns the stream.
        turns = f"/api/chat/sessions/{sid}/turns"
        status, held = post(turns, {"message": "wait for steer", "client_turn_id": "held"})
        assert status == 202
        fixture["wait_for_active_turn"](store, session_id=sid, turn_id=held["turn_id"], require_upstream=True)

        def advertised_steering():
            connection = http.client.HTTPConnection(*server.server_address, timeout=20)
            try:
                connection.request("GET", f"/api/chat/sessions/{sid}", headers=grant)
                response = connection.getresponse()
                assert response.status == 200
                return json.loads(response.read())["session"]["steering"]
            finally:
                connection.close()

        from unittest.mock import patch
        assert advertised_steering() is True
        with patch.object(type(runtime.adapters[sid]), "capabilities", return_value={"steering": False}, create=True):
            assert advertised_steering() is False

        queued = {"delivery": "queue", "client_turn_id": "queued-file", "message": "", "uploads": [uploaded["id"]]}
        status, first = post(turns, queued)
        assert status == 202 and first["created"] is True
        status, retry = post(turns, queued)
        assert status == 202 and retry["created"] is False and retry["turn_id"] == first["turn_id"]
        # Queued user row materializes on promotion/claim; queue membership stays in queued_turns.
        assert not any(row.get("turn_id") == first["turn_id"] for row in store.messages(sid))
        assert [row["turn_id"] for row in store.queued_turns(sid, strict=True)] == [first["turn_id"]]
        steer = {"message": "finish", "client_ingress_id": "once"}
        from loopx.capabilities.native_chat import queued_admission

        joining, joined = threading.Event(), threading.Event()
        join = runtime.steering_writes.wait
        record = queued_admission.record_steering_delivery

        def observe_join(session_id, turn_id):
            joining.set()
            join(session_id, turn_id)
            joined.set()

        def slow_record(*args, **kwargs):
            assert joining.wait(8)
            # Cross the former five-second deadline with the write still pending.
            assert not joined.wait(5.25)
            assert store.load_turn(sid, held["turn_id"])["status"] != "completed"
            record(*args, **kwargs)

        with patch.object(runtime.steering_writes, "wait", observe_join), patch.object(
            queued_admission, "record_steering_delivery", slow_record
        ):
            for created in (True, False):
                status, ack = post(f"{turns}/{held['turn_id']}/steer", steer)
                assert status == 200 and ack["created"] is created and ack["status"] == "delivered"
                assert ack["session_id"] == sid and ack["turn_id"] == held["turn_id"]
        assert joined.wait(8)
        completed = runtime.wait_for_turn(session_id=sid, turn_id=first["turn_id"], timeout_sec=15)
        assert completed["status"] == "completed" and str(prompt_path) in capture.read_text()
        rows = [row for row in store.messages(sid) if row.get("turn_id") == first["turn_id"] and row["role"] == "user"]
        assert [row["uploads"] for row in rows] == [[uploaded]]
        history = [row for row in store.messages(sid) if row.get("turn_id") == held["turn_id"]]
        assert [row["role"] for row in history] == ["user", "user", "agent"]
        assert history[1]["text"] == "finish"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)
        runtime.close()


def test_store_upload_unlinks_published_blob_when_metadata_write_fails(tmp_path, monkeypatch):
    """A metadata failure after the blob replace must not leave an orphan blob."""
    from loopx.chat import steward_uploads

    session_id = "sess-cleanup-0123456789abcdef"
    upload_id = "a" * 32
    directory = uploads_dir(tmp_path, session_id)

    def boom(_path, _metadata, **kwargs):
        raise OSError("metadata disk full")

    monkeypatch.setattr(steward_uploads, "write_json_atomic", boom)

    with pytest.raises(OSError, match="metadata disk full"):
        store_upload(
            tmp_path, session_id,
            upload_id=upload_id, data=b"orphan-check-bytes",
            filename="notes.txt", mime_type="text/plain",
        )

    published = directory / f"{upload_id}-notes.txt"
    assert not published.exists(), "the published blob must be rolled back on metadata failure"
    # No metadata record and no temp files may remain either.
    assert not (directory / f"{upload_id}.json").exists()
    assert list(directory.glob(".*.tmp")) == []
    assert list(directory.glob(".*-meta-*.tmp")) == []

def test_long_unicode_filename_roundtrips_and_changed_bytes_do_not_dispatch(http_store):
    store, sessions, _, request = http_store
    sid = str(sessions["owner"]["session_id"])
    name = "报告📎" * 35 + ".txt"
    status, _, raw = request("POST", f"/api/chat/sessions/{sid}/uploads", b"original",
                             {"X-Filename": quote(name), "Content-Type": "text/plain"})
    assert status == 201, raw
    upload = json.loads(raw)["upload"]
    assert upload["name"] == name
    status, headers, data = request("GET", upload["download_url"])
    assert status == 200 and data == b"original" and quote(name) in headers["Content-Disposition"]
    path = next(uploads_dir(store.root, sid).glob("*.txt"))
    assert len(path.name.encode()) <= 255
    assert str(path) in upload_prompt_block(store.root, sid, [upload])
    path.write_bytes(b"modified")
    assert request("GET", upload["download_url"])[0] == 404
    with pytest.raises(UploadNotFoundError):
        upload_prompt_block(store.root, sid, [upload])


def test_private_metadata_and_history_must_still_match(tmp_path):
    sid = "owner"
    upload = store_upload(tmp_path, sid, upload_id="a" * 32, data=b"original",
                          filename="notes.txt", mime_type="text/plain")
    path = next(uploads_dir(tmp_path, sid).glob("*.json"))
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    path.write_text(json.dumps({**json.loads(path.read_text()), "mime_type": "application/octet-stream"}))
    with pytest.raises(UploadNotFoundError):
        upload_prompt_block(tmp_path, sid, [upload])


def test_files_take_part_in_message_replay_and_are_never_silently_steered(tmp_path):
    from loopx.chat import ChatMessagePayloadConflictError
    from loopx.control_plane.chat_turn_acceptance import plan_queued_chat_steering

    store = make_store(tmp_path)
    sid = str(make_session(store)["session_id"])
    upload = store_upload(store.root, sid, upload_id="b" * 32, data=b"file",
                          filename="file.txt", mime_type="text/plain")
    turn = {"turn_id": "next", "status": "queued", "origin": "web", "uploads": [upload]}
    plan = plan_queued_chat_steering(
        {"status": "busy", "active_turn_id": "now"}, turn,
        {"turn_id": "now", "status": "running", "origin": "web"}, None,
        ingress_id="add", operation_id="send", target="now", phase="prepare", web_origin_only=True,
    )
    assert plan == {"action": "reject", "error_code": "queue_steering_attachments_unavailable"}
    store.append_message(sid, message_id="same", role="user", text="read", uploads=[upload])
    with pytest.raises(ChatMessagePayloadConflictError):
        store.append_message(sid, message_id="same", role="user", text="read")


def test_prepared_and_replayed_turns_bind_the_same_uploads(tmp_path, monkeypatch):
    from loopx.control_plane.chat_turn_acceptance import ManagedTurnReplayConflictError

    import os
    store = make_store(tmp_path)
    sid = str(make_session(store)["session_id"])
    upload = store_upload(store.root, sid, upload_id="c" * 32, data=b"report",
                          filename="report.txt", mime_type="text/plain")
    def submit(files):
        return store.accept_managed_turn(sid, client_turn_id="replay", message="read", uploads=files)

    messages_path = store.sessions_root / sid / "messages.jsonl"
    messages_path.touch(exist_ok=True)
    hardlink = messages_path.with_name(f"{messages_path.name}.hardlink")
    os.link(messages_path, hardlink)
    try:
        with pytest.raises(OSError):
            submit([upload])
        assert messages_path.read_bytes() == b""
    finally:
        if hardlink.exists():
            hardlink.unlink()
    with pytest.raises(ManagedTurnReplayConflictError):
        submit(None)
    submit([upload])
    with pytest.raises(ManagedTurnReplayConflictError):
        submit(None)
    assert not submit([upload]).created
    assert [row.get("uploads") for row in store.messages(sid)] == [[upload]]
