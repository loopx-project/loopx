"""Ordinary browser queue intent through real HTTP, store and native stdio."""

import json
import time

import pytest

from loopx.chat import CHAT_RESPONSE_EXAMPLE_SUFFIX
from test_chat_ordinary_project import ordinary  # noqa: F401


def queue_input_body(action="edit", revision=0, operation="input-1", message="Corrected queued input."):
    return {"action": action, "expected_revision": revision, "operation_id": operation,
            **({"message": message} if action == "edit" else {})}


@pytest.mark.parametrize("delivery", [None, "queue"])
@pytest.mark.parametrize("warm", [False, True])
def test_http_replay_read_failure_preserves_one_dispatch(ordinary, monkeypatch, delivery, warm):  # noqa: F811
    from loopx.chat.store import ChatSessionStore

    store, runtime, contexts, request, capture, *_ = ordinary
    sid = request("/api/chat/sessions", {"context_kind": "project",
                  "project_ref": contexts.available()[0]["project_ref"]})[1]["session_id"]
    endpoint = f"/api/chat/sessions/{sid}/turns"
    body = {"message": "Return the original answer", "client_turn_id": "same-request"}
    if delivery:
        body["delivery"] = delivery
    try:
        code, first = request(endpoint, body)
        assert code == 202
        assert runtime.wait_for_turn(session_id=sid, turn_id=first["turn_id"], timeout_sec=10)["status"] == "completed"
        with runtime.lock:
            queue_worker = runtime.session_queue_threads.get(sid)
        if queue_worker is not None:
            queue_worker.join(timeout=10)
            assert not queue_worker.is_alive()
        path, messages = store._turn_path(sid, first["turn_id"]), store.messages(sid)
        if warm:
            store.queued_turns(sid, strict=True)
        else:
            store._forget_client_turn_hint(sid, body["client_turn_id"])
        # Only interrupt the store's replay read, after HTTP preflight. A
        # directory in place of the file forces an I/O error even as root.
        method = "create_queued_turn" if delivery else "accept_managed_turn"
        accept = getattr(store, method)
        backup = path.with_suffix(".saved")

        attempts = 0

        def unavailable(*args, **kwargs):
            nonlocal attempts
            attempts += 1
            if attempts > 1:
                return accept(*args, **kwargs)
            path.rename(backup)
            try:
                path.mkdir()
                return accept(*args, **kwargs)
            finally:
                path.rmdir()
                backup.rename(path)

        with monkeypatch.context() as patch:
            patch.setattr(store, method, unavailable)
            code, response = request(endpoint, body)
            assert attempts == 1
            assert code == 503, response
            assert response["error_code"] == "chat_turn_acceptance_unavailable"
            assert response["turn_replay_safe"] is True
            assert "delivery_state" not in response
        assert ChatSessionStore(store.root.parent).messages(sid) == messages
        code, replayed = request(endpoint, body)
        assert code == 202 and replayed["turn_id"] == first["turn_id"] and not replayed["created"]
        assert request(endpoint, {**body, "message": "Different input with the same identity"})[0] == 400
        assert sum(json.loads(line).get("method") == "turn/start" for line in capture.read_text().splitlines()) == 1
    finally:
        runtime.close()


def test_edit_cancel_and_admission_retries_keep_exact_input_history_and_active_turn(ordinary):  # noqa: F811
    store, runtime, contexts, request, capture, *_ = ordinary
    sid, active, queued, original = held_queue(ordinary)
    path = f"/api/chat/sessions/{sid}/queue/{queued}/input"
    before = capture.read_bytes()
    code, queue = request(f"/api/chat/sessions/{sid}/queue")
    assert code == 200
    pending, = queue["turns"]
    assert pending["turn_id"] == queued and pending["input_mutation_allowed"] is True
    assert request(path)[0] == 404
    assert store.load_turn(sid, queued)["message"] == original["message"]  # GET never mutates.
    body = queue_input_body()
    code, edited = request(path, body)
    assert code == 200 and edited["input_revision"] == 1
    assert request(path, body) == (code, edited)
    assert request(path, queue_input_body(operation="stale"))[1]["error_code"] == "queue_input_revision_conflict"
    # A lost original admission ACK cannot overwrite the explicit edit.
    assert request(f"/api/chat/sessions/{sid}/turns", original)[1]["turn_id"] == queued
    edited_turn = store.load_turn(sid, queued)
    assert edited_turn["message"] == body["message"]
    assert edited_turn["_queue_original_message"] == original["message"]
    assert [op["operation_id"] for op in edited_turn["_queue_operations"]] == ["input-1"]
    assert not any(m.get("turn_id") == queued for m in store.messages(sid))
    queued_page = request(f"/api/chat/sessions/{sid}?turn_id={queued}&message_limit=200")[1]["messages"]
    assert queued_page[0]["text"] == body["message"]
    assert queued_page[0]["queue_input_revision"] == 1
    cancel = queue_input_body("cancel", 1, "cancel-1")
    result = request(path, cancel)
    assert result[0] == 200 and request(path, cancel) == result
    assert request(path, body) == (code, edited)  # receipt replay, not another edit
    assert store.load_turn(sid, queued)["status"] == "interrupted"
    snapshot = request(f"/api/chat/sessions/{sid}")[1]
    assert not any(row.get("turn_id") == queued for row in snapshot["messages"])
    assert not any(row.get("turn_id") == queued for row in store.messages(sid))
    assert store.load_session(sid)["active_turn_id"] == active
    assert request(f"/api/chat/sessions/{sid}/queue")[1]["turns"] == []
    assert len([e for e in store.events_after(sid, queued, None) if e["kind"] == "turn.interrupted"]) == 1
    assert capture.read_bytes() == before  # edit/cancel never issue native I/O


def test_partial_edit_is_reserved_and_recovers_the_same_operation_after_reopening(ordinary):  # noqa: F811
    from loopx.chat.store import ChatSessionStore
    store, runtime, contexts, request, capture, *_ = ordinary
    sid, active, queued, _ = held_queue(ordinary)
    path = f"/api/chat/sessions/{sid}/queue/{queued}/input"
    body = queue_input_body()
    # Link the event log so append fails after reservation, before publication.
    events = store._event_path(sid, queued)
    link = events.with_suffix(".linked")
    before = events.read_bytes()
    link.hardlink_to(events)
    try:
        assert request(path, body)[0] == 503
    finally:
        link.unlink()
    turn = store._turn_path(sid, queued)
    reserved = turn.read_bytes()
    assert events.read_bytes() == before
    reopened = ChatSessionStore(store.root.parent)
    assert reopened.queued_turns(sid) == []
    assert reopened.queued_turns(sid, include_reserved=True)[0]["_queue_mutation"]["operation_id"] == "input-1"
    partial_row = request(f"/api/chat/sessions/{sid}/queue")[1]["turns"][0]
    assert partial_row["turn_id"] == queued and partial_row["input_mutation_allowed"] is False
    assert request(path, queue_input_body(operation="replacement"))[1]["error_code"] == "queue_mutation_in_progress"
    assert request(f"/api/chat/sessions/{sid}/queue/{queued}/steer", {
        "target_turn_id": active, "client_ingress_id": "do-not-send"})[1]["error_code"] == "queue_mutation_in_progress"
    code, receipt = request(path, body)
    assert code == 200
    recorded = events.read_bytes()
    assert recorded != before
    # Reconstruct the later crash window with the actual reservation and
    # committed event, but without the final Turn write. Replay must dedupe it.
    turn.write_bytes(reserved)
    assert request(path, body) == (code, receipt)
    assert events.read_bytes() == recorded
    repaired = reopened.load_turn(sid, queued)
    assert "_queue_mutation" not in repaired
    assert repaired["message"] == body["message"] and repaired["input_revision"] == 1
    assert [op["operation_id"] for op in repaired["_queue_operations"]] == ["input-1"]
    assert not any(m.get("turn_id") == queued for m in store.messages(sid))
    assert len([e for e in store.events_after(sid, queued, None) if e["kind"] == "turn.input_edited"]) == 1


@pytest.mark.parametrize("action", ["edit", "cancel"])
def test_input_change_and_queue_claim_have_both_serial_orders(ordinary, monkeypatch, action):  # noqa: F811
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    from loopx.file_lock import _effect_mutation_lock_path
    store, runtime, contexts, request, capture, *_ = ordinary
    monkeypatch.setattr(runtime, "resume_session_queue", lambda **_: None)
    sid, active, queued, _ = held_queue(ordinary)
    # Stop this isolated native fixture through its real owner; no automatic
    # queue worker is installed, so the following claims have controlled order.
    runtime.interrupt_turn(session_id=sid, turn_id=active)
    runtime.wait_for_turn(session_id=sid, turn_id=active, timeout_sec=10)
    mutation_started, claiming_started = Event(), Event()
    mutate = store.mutate_queued_input

    def edit(*args, **kwargs):
        mutation_started.set()
        return mutate(*args, **kwargs)

    monkeypatch.setattr(store, "mutate_queued_input", edit)

    def claim():
        claiming_started.set()
        return store.claim_next_queued_turn(sid, host_claim_id="test-host")

    # Mutation acquires Session before Turn. Hold only the latter so the
    # actual store transaction, not a test helper, must exclude the claim.
    session_lock = _effect_mutation_lock_path(store._session_path(sid))
    with ThreadPoolExecutor(max_workers=2) as pool:
        with store._locked_turn_path(sid, queued, "pause_queue_edit"):
            changing = pool.submit(request, f"/api/chat/sessions/{sid}/queue/{queued}/input", queue_input_body(action))
            assert mutation_started.wait(5)
            deadline = time.monotonic() + 5
            while not session_lock.exists() and not changing.done() and time.monotonic() < deadline:
                time.sleep(0.01)
            assert session_lock.exists() and not changing.done()
            claiming = pool.submit(claim)
            assert claiming_started.wait(5) and not claiming.done()
        assert changing.result(timeout=10)[0] == 200
        claimed = claiming.result(timeout=10)
    if action == "edit":
        assert claimed["turn_id"] == queued and claimed["input_revision"] == 1
        assert claimed["message"] == "Corrected queued input."
    else:
        assert claimed is None
    other, _ = store.create_queued_turn(sid, client_turn_id="other", message="Already claimed.", origin="web")
    if claimed:
        store.release_active_turn(sid, queued)
    assert store.claim_next_queued_turn(sid, host_claim_id="test-host")["turn_id"] == other["turn_id"]
    before = store.load_turn(sid, other["turn_id"])
    rejected = request(f"/api/chat/sessions/{sid}/queue/{other['turn_id']}/input", queue_input_body(action))
    assert rejected[0] == 409 and rejected[1]["error_code"] == "queue_turn_already_started"
    assert store.load_turn(sid, other["turn_id"]) == before


def test_mutation_respects_revoked_scope_external_source_and_other_session(ordinary):  # noqa: F811
    from loopx.capabilities.native_chat.project_context import ChatProjectContexts
    store, runtime, contexts, request, capture, *_ = ordinary
    sid, active, queued, _ = held_queue(ordinary)
    external, _ = store.create_queued_turn(sid, client_turn_id="external", message="Original external request", origin="external")
    assert request(f"/api/chat/sessions/{sid}/queue/{external['turn_id']}/input", queue_input_body())[1]["error_code"] == "queue_mutation_source_unavailable"
    original = store.load_turn(sid, queued)
    other = store.create_session(goal_id="other", agent_id="codex", adapter_kind="codex", upstream_thread_id="other-thread")
    assert request(f"/api/chat/sessions/{other['session_id']}/queue/{queued}/input", queue_input_body())[0] == 404
    runtime.project_contexts = ChatProjectContexts([])
    assert request(f"/api/chat/sessions/{sid}/queue/{queued}/input", queue_input_body())[0] == 400
    assert store.load_turn(sid, queued) == original


def test_edited_input_and_attachments_are_actually_dispatched_once(ordinary):  # noqa: F811
    import base64
    store, runtime, contexts, request, capture, *_ = ordinary
    data = b"# Original source\nKeep this attachment.\n"
    attachment = {"id": "source", "name": "source.md", "mime_type": "text/markdown",
                  "size": len(data), "data_url": "data:text/markdown;base64," + base64.b64encode(data).decode()}
    sid, active, queued, _ = held_queue(ordinary, attachments=[attachment])
    body = queue_input_body()
    assert request(f"/api/chat/sessions/{sid}/queue/{queued}/input", body)[0] == 200
    runtime.steer_active_turn(session_id=sid, expected_turn_id=active, client_ingress_id="finish-current", message="Finish current work.")
    assert runtime.wait_for_turn(session_id=sid, turn_id=queued, timeout_sec=10)["status"] == "completed"
    calls = [json.loads(line) for line in capture.read_text().splitlines()]
    starts = [c for c in calls if c["method"] == "turn/start"]
    assert len(starts) == 2
    inputs = json.dumps(starts[1]["params"]["input"])
    assert body["message"] in inputs and "Keep this attachment." in inputs
    assert store.load_turn(sid, queued)["attachments"] == [attachment]
    # Rechecking the applied edit after native execution cannot start it again.
    before = capture.read_bytes()
    assert request(f"/api/chat/sessions/{sid}/queue/{queued}/input", body)[0] == 200
    assert capture.read_bytes() == before


@pytest.mark.parametrize("provider", ["file", "sqlite"])
def test_goal_queue_input_http_with_canonical_goal_providers(ordinary, tmp_path, monkeypatch, provider):  # noqa: F811
    from tests.control_plane.canonical_authority_fixture import promoted_create_fixture, isolate_sqlite_runtime
    from loopx.control_plane.coordination.local_authority import read_canonical_todos_if_promoted
    (tmp_path / "provider").mkdir()
    isolate_sqlite_runtime(tmp_path / "provider", monkeypatch)
    registry, root, state = promoted_create_fixture(tmp_path / "goal-source", provider=provider)
    store, runtime, contexts, request, capture, *_ = ordinary
    server = next(c.cell_contents for c in request.__closure__ if hasattr(c.cell_contents, "serve_forever"))
    server.registry_path, runtime.registry_path = registry, registry
    server.runtime_root_override = str(root)
    before = read_canonical_todos_if_promoted(runtime_root=root, goal_id="goal-a")
    session = store.create_session(goal_id="goal-a", agent_id="codex", adapter_kind="codex", upstream_thread_id="goal-thread")
    sid = session["session_id"]
    queued, _ = store.create_queued_turn(sid, client_turn_id="goal-input", message="Original Goal input.", origin="web")
    qid = queued["turn_id"]
    assert request(f"/api/chat/sessions/{sid}/queue")[0] == 200
    path = f"/api/chat/sessions/{sid}/queue/{qid}/input"
    original_turn = store.load_turn(sid, qid)
    original_messages = store.messages(sid)
    original_events = store.events_after(sid, qid, None)
    original_session = store.load_session(sid)
    for index, action in enumerate([
        None, False, 0, {}, [], ["edit"], ["cancel"], [["edit"]], {"toString": "edit"}, "unknown",
    ]):
        invalid = {"action": action, "operation_id": f"invalid-{index}", "expected_revision": 0}
        response = request(path, invalid)
        assert store.load_turn(sid, qid) == original_turn, response
        assert store.messages(sid) == original_messages
        assert store.events_after(sid, qid, None) == original_events
        assert store.load_session(sid) == original_session
        assert not capture.exists()
        assert response[0] == 409, response
    assert request(path, queue_input_body())[0] == 200
    history = request(f"/api/chat/sessions/{sid}?turn_id={qid}&message_limit=200")[1]["messages"]
    assert history[0]["text"] == "Corrected queued input." and history[0]["queue_input_revision"] == 1
    assert request(path, queue_input_body("cancel", 1, "goal-cancel"))[0] == 200
    assert store.load_turn(sid, qid)["status"] == "interrupted"
    after = read_canonical_todos_if_promoted(runtime_root=root, goal_id="goal-a")
    assert after["provider_revision"] == before["provider_revision"]
    assert after["todos"] == before["todos"] and not capture.exists()


def wait_for_active_turn(store, session_id, turn_id):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        turn = store.load_turn(session_id, turn_id)
        if turn and turn.get("status") == "running" and turn.get("upstream_turn_id"):
            return turn
        time.sleep(0.02)
    raise AssertionError(f"Turn did not reach its native active state: {turn}")


def held_queue(project_fixture, text="Check the second source.", attachments=None):
    store, runtime, contexts, request, capture, *_ = project_fixture
    sid = request("/api/chat/sessions", {"context_kind": "project",
        "project_ref": contexts.available()[0]["project_ref"]})[1]["session_id"]
    first = request(f"/api/chat/sessions/{sid}/turns", {
        "message": "wait for steer", "client_turn_id": "held"})[1]
    wait_for_active_turn(store, sid, first["turn_id"])
    body = {"message": text, "client_turn_id": "pending", "delivery": "queue"}
    if attachments:
        body["attachments"] = attachments
    code, queued = request(f"/api/chat/sessions/{sid}/turns", body)
    assert code == 202
    return sid, first["turn_id"], queued["turn_id"], body


def test_queue_read_is_ordered_bounded_read_only_and_full_input_remains_readable(ordinary):  # noqa: F811
    store, runtime, contexts, request, capture, *_ = ordinary
    text = ("A long original input.\n" * 600).strip()
    sid, active, queued, _ = held_queue(ordinary, text)
    before = capture.read_bytes()
    code, snapshot = request(f"/api/chat/sessions/{sid}/queue")
    assert code == 200 and snapshot["session_id"] == sid
    assert snapshot["active_turn_id"] == active
    assert [(t["turn_id"], t["character_count"], t["preview"]) for t in snapshot["turns"]] == [(queued, len(text), text[:240])]
    assert snapshot["turns"][0]["steering"] is None
    assert store.load_session(sid)["active_turn_id"] == active
    assert capture.read_bytes() == before
    assert request(f"/api/chat/sessions/{sid}?turn_id={queued}&message_limit=200")[1]["messages"][0]["text"] == text
    # Corruption cannot quietly turn an unknown queue into an empty success.
    original = store.load_turn(sid, queued)
    for invalid in [{**original, "status": "invented"}, {**original, "status": []},
                    {**original, "_queue_steering": {"schema_version": "invalid"}}]:
        store._turn_path(sid, queued).write_text(json.dumps(invalid))
        assert request(f"/api/chat/sessions/{sid}/queue")[0] == 503
    store._turn_path(sid, queued).write_text("{")
    assert request(f"/api/chat/sessions/{sid}/queue")[0] == 503


def test_mixed_queue_timestamps_keep_readback_and_claim_in_utc_order(ordinary):  # noqa: F811
    store, _runtime, contexts, request, capture, *_ = ordinary
    project = contexts.resolve(contexts.available()[0]["project_ref"])
    sid = store.create_session(
        goal_id=None, agent_id="codex", adapter_kind="codex_app_server",
        upstream_thread_id="fixture", upstream_mode="chat",
        channel_id=project["channel_id"], project_context=project["context"],
    )["session_id"]
    timestamps = {
        "expired": "2000-01-01T00:00:00Z",
        "earlier": "2026-02-03T10:00:00Z",
        "later": "2026-02-03T10:00:00.000001Z",
        "equal-offset": "2026-02-03T18:00:00+08:00",
    }
    turns = {}
    for client_id, stamp in timestamps.items():
        turn, created = store.create_queued_turn(
            sid, client_turn_id=client_id, message=client_id, origin="web",
        )
        assert created
        turns[client_id] = turn["turn_id"]
        path = store._turn_path(sid, turn["turn_id"])
        path.write_text(json.dumps({**turn, "created_at": stamp}), encoding="utf-8")
    store.update_turn(sid, turns["expired"], expires_at="2000-01-01T00:00:01Z")

    code, snapshot = request(f"/api/chat/sessions/{sid}/queue")
    assert code == 200 and snapshot["active_turn_id"] is None
    claimed = store.claim_next_queued_turn(sid, host_claim_id="fixture-claim")
    assert claimed is not None

    assert (
        [(row["turn_id"], row["created_at"]) for row in snapshot["turns"]],
        claimed["turn_id"],
    ) == (
        [(turns[key], timestamps[key]) for key in ("expired", "earlier", "equal-offset", "later")],
        turns["earlier"],
    )
    assert store.load_session(sid)["active_turn_id"] == turns["earlier"]
    assert store.load_turn(sid, turns["expired"])["status"] == "timed_out"
    assert not capture.exists()


def test_queued_steering_uses_original_input_once_and_replays_after_target_finished(ordinary):  # noqa: F811
    store, runtime, contexts, request, capture, *_ = ordinary
    sid, active, queued, original = held_queue(ordinary)
    path = f"/api/chat/sessions/{sid}/queue/{queued}/steer"
    body = {"target_turn_id": active, "client_ingress_id": "insert-original"}
    assert request(path)[0] == 404  # GET never mutates a queue.
    code, result = request(path, body)
    assert code == 200 and result["status"] == "delivered"
    assert runtime.wait_for_turn(session_id=sid, turn_id=active, timeout_sec=10)["status"] == "completed"
    assert request(path, body) == (code, result)
    assert request(f"/api/chat/sessions/{sid}/turns", original)[1]["turn_id"] == queued
    assert store.load_turn(sid, queued)["status"] == "completed"
    assert request(f"/api/chat/sessions/{sid}/queue")[1]["turns"] == []
    rows = [json.loads(line) for line in capture.read_text().splitlines()]
    assert len([r for r in rows if r["method"] == "turn/start"]) == 1
    steers = [r for r in rows if r["method"] == "turn/steer"]
    assert len(steers) == 1 and steers[0]["params"]["input"][0]["text"] == original["message"]
    assert [r["text"] for r in store.messages(sid) if r["role"] == "user"] == ["wait for steer", original["message"]]
    completions = [e for e in store.events_after(sid, queued, None) if e["kind"] == "turn.completed"]
    assert len(completions) == 1
    assert completions[0]["payload"]["steered_into_turn_id"] == active
    assert completions[0]["payload"]["response"]["message"] == ""


def test_unknown_native_delivery_stays_reserved_across_reload_retry_and_queue_claim(ordinary, monkeypatch):  # noqa: F811
    store, runtime, contexts, request, capture, *_ = ordinary
    sid, active, queued, _ = held_queue(ordinary)
    adapter = runtime.adapters[sid]
    calls = []

    def uncertain(*args):
        calls.append(args)
        raise TimeoutError("native acknowledgement lost")

    with monkeypatch.context() as patch:
        patch.setattr(adapter, "steer_turn", uncertain)
        path = f"/api/chat/sessions/{sid}/queue/{queued}/steer"
        body = {"target_turn_id": active, "client_ingress_id": "lost"}
        assert request(path, body)[0] == 409
        assert request(path, body)[0] == 409
        assert request(path, {**body, "client_ingress_id": "new"})[1]["error_code"] == "queue_steering_in_progress"
    assert len(calls) == 1
    monkeypatch.setattr("loopx.chat.ingress.SESSION_QUEUE_MAX_PENDING", 1)
    assert request(f"/api/chat/sessions/{sid}/turns", {
        "message": "No capacity escape", "client_turn_id": "over-capacity", "delivery": "queue"})[0] == 429
    # A fresh store instance sees the same durable pending input and reservation.
    from loopx.chat.store import ChatSessionStore
    fresh = ChatSessionStore(store.root.parent)
    assert fresh.queued_turns(sid) == []
    held = fresh.queued_turns(sid, include_reserved=True)
    assert len(held) == 1 and held[0]["_queue_steering"]["operation_id"] == "lost"
    runtime.steer_active_turn(session_id=sid, expected_turn_id=active,
        client_ingress_id="release-active", message="Complete this check.")
    runtime.wait_for_turn(session_id=sid, turn_id=active, timeout_sec=10)
    assert fresh.claim_next_queued_turn(sid) is None
    pending_row = request(f"/api/chat/sessions/{sid}/queue")[1]["turns"][0]
    assert pending_row["steering"]["status"] == "pending"
    assert pending_row["input_mutation_allowed"] is False


def _lost_steering_ack(runtime, evidence):
    from pathlib import Path

    fake = Path(runtime.codex_bin)
    source = fake.read_text()
    source = source.replace("turn_status = {}", "turn_status = {}\nsteering_inputs = []", 1)
    marker = '    elif method == "turn/steer":'
    assert source.count(marker) == 1
    source = source.replace(marker, '''    elif method == "turn/steer" and "Read the original receipt" in json.dumps(request["params"]):
        assert request["params"]["expectedTurnId"] == active_turn
        steering_inputs.append({"turnId": active_turn, "item": {
            "id": "native-message", "type": "userMessage",
            "clientId": request["params"].get("clientUserMessageId"),
            "content": request["params"]["input"],
        }})
        continue
    elif method == "thread/items/list" and steering_inputs:
        item = json.loads(json.dumps(steering_inputs[0]))
        evidence = EVIDENCE
        if evidence == "wrong-id":
            item["item"]["clientId"] = "another-input"
        elif evidence == "wrong-text":
            item["item"]["content"][0]["text"] = "Different input"
        elif evidence == "wrong-turn":
            item["turnId"] = "another-turn"
        if evidence == "empty":
            result = {"data": [], "nextCursor": None}
        elif evidence == "duplicate":
            result = {"data": [item, item], "nextCursor": None}
        elif evidence == "incomplete":
            result = {"data": [item], "nextCursor": "repeated"}
        elif "cursor" not in request["params"]:
            other = json.loads(json.dumps(item))
            other["item"]["clientId"] = "same-text-different-input"
            result = {"data": [other], "nextCursor": "original"}
        else:
            result = {"data": [item], "nextCursor": None}
''' .replace("EVIDENCE", repr(evidence)) + marker, 1)
    fake.write_text(source)


@pytest.mark.parametrize("evidence", ["confirmed", "empty", "wrong-id", "wrong-text", "wrong-turn", "duplicate", "incomplete"])
def test_check_insertion_reads_every_original_native_page_without_sending_again(ordinary, evidence):  # noqa: F811
    store, runtime, _, request, capture, *_ = ordinary
    _lost_steering_ack(runtime, evidence)
    sid, active, queued, original = held_queue(ordinary, "Read the original receipt.\nKeep every line.")
    runtime.adapters[sid].session.response_timeout_sec = 0.35
    path = f"/api/chat/sessions/{sid}/queue/{queued}/steer"
    body = {"target_turn_id": active, "client_ingress_id": "check-original"}
    assert request(path, body)[0] == 409
    assert store.claim_next_queued_turn(sid) is None
    code, result = request(path, body)
    assert code == (200 if evidence == "confirmed" else 409), result
    rows = [json.loads(row) for row in capture.read_text().splitlines()]
    steers = [row for row in rows if row["method"] == "turn/steer"]
    assert len(steers) == 1
    saved = next((store._session_dir(sid) / "ingress").glob("queue-steer-*.json"))
    receipt = json.loads(saved.read_text())
    assert steers[0]["params"]["clientUserMessageId"] == receipt["native_steering"]["client_message_id"]
    assert receipt["native_steering"]["local_turn_id"] == active
    assert store.load_turn(sid, queued)["message"] == original["message"]
    assert len([row for row in rows if row["method"] == "turn/start"]) == 1
    if evidence == "confirmed":
        assert result["status"] == "delivered"
        assert store.load_turn(sid, queued)["status"] == "completed"
        assert request(path, body)[0] == 200
        assert len([row for row in store.events_after(sid, active, None) if row["kind"] == "turn.steered"]) == 1
    else:
        assert store.load_turn(sid, queued)["_queue_steering"]["status"] == "pending"
        assert store.claim_next_queued_turn(sid) is None


def test_native_readback_can_confirm_after_the_original_turn_has_finished(ordinary):  # noqa: F811
    store, runtime, _, request, capture, *_ = ordinary
    _lost_steering_ack(runtime, "confirmed")
    sid, active, queued, _ = held_queue(ordinary, "Read the original receipt.")
    runtime.adapters[sid].session.response_timeout_sec = 0.35
    path = f"/api/chat/sessions/{sid}/queue/{queued}/steer"
    body = {"target_turn_id": active, "client_ingress_id": "finished-original"}
    assert request(path, body)[0] == 409
    runtime.steer_active_turn(session_id=sid, expected_turn_id=active,
        client_ingress_id="finish", message="Complete the original Turn.")
    runtime.wait_for_turn(session_id=sid, turn_id=active, timeout_sec=5)
    assert store.load_turn(sid, active)["status"] == "completed"
    assert request(path, body)[0] == 200
    assert store.load_turn(sid, queued)["status"] == "completed"
    assert len([row for row in capture.read_text().splitlines() if json.loads(row)["method"] == "turn/steer"]) == 2


@pytest.mark.parametrize("change", ["legacy", "source"])
def test_unidentified_or_rebound_native_input_stays_unknown_without_history_reads(ordinary, change, monkeypatch):  # noqa: F811
    store, runtime, _, request, capture, *_ = ordinary
    _lost_steering_ack(runtime, "confirmed")
    sid, active, queued, _ = held_queue(ordinary, "Read the original receipt.")
    adapter = runtime.adapters[sid]
    adapter.session.response_timeout_sec = 0.35
    path = f"/api/chat/sessions/{sid}/queue/{queued}/steer"
    body = {"target_turn_id": active, "client_ingress_id": "unknown-original"}
    assert request(path, body)[0] == 409
    if change == "legacy":
        receipt = next((store._session_dir(sid) / "ingress").glob("queue-steer-*.json"))
        store.update_ingress_receipt(sid, json.loads(receipt.read_text())["client_ingress_id"], native_steering=None)
    else:
        monkeypatch.setattr(adapter.session, "thread_id", "replacement-thread")
    assert request(path, body)[0] == 409
    rows = [json.loads(row) for row in capture.read_text().splitlines()]
    assert len([row for row in rows if row["method"] == "turn/steer"]) == 1
    assert not [row for row in rows if row["method"] == "thread/items/list"]
    assert store.load_turn(sid, queued)["_queue_steering"]["status"] == "pending"


def test_checking_direct_steering_recovers_partial_transcript_writes_once(ordinary, monkeypatch):  # noqa: F811
    store, runtime, _, request, capture, *_ = ordinary
    _lost_steering_ack(runtime, "confirmed")
    sid, active, _, _ = held_queue(ordinary)
    runtime.adapters[sid].session.response_timeout_sec = 0.35
    path = f"/api/chat/sessions/{sid}/turns/{active}/steer"
    body = {"client_ingress_id": "direct-readback", "message": "Read the original receipt.\nRetain both lines."}
    assert request(path, body)[0] != 200
    original = store.update_ingress_receipt
    failures = []

    def fail_after_transcript(session_id, ingress_id, **changes):
        if changes.get("status") == "delivered" and not failures:
            failures.append(ingress_id)
            raise OSError("fixture receipt write interruption")
        return original(session_id, ingress_id, **changes)

    with monkeypatch.context() as patch:
        patch.setattr(store, "update_ingress_receipt", fail_after_transcript)
        failed_code, failed = request(path, body)
        assert failed_code == 409 and failed["delivery_state"] == "unresolved"
    assert failures == [body["client_ingress_id"]]
    assert request(path, body)[0] == 200
    assert request(path, body)[0] == 200
    assert len([row for row in store.messages(sid) if row["text"] == body["message"]]) == 1
    assert len([row for row in store.events_after(sid, active, None) if row["kind"] == "turn.steered"]) == 1
    assert len([row for row in capture.read_text().splitlines() if json.loads(row)["method"] == "turn/steer"]) == 1


def test_concurrent_direct_recovery_serializes_the_original_send_and_readback(ordinary):  # noqa: F811
    from concurrent.futures import ThreadPoolExecutor

    store, runtime, _, request, capture, *_ = ordinary
    _lost_steering_ack(runtime, "confirmed")
    sid, active, _, _ = held_queue(ordinary)
    runtime.adapters[sid].session.response_timeout_sec = 0.35
    path = f"/api/chat/sessions/{sid}/turns/{active}/steer"
    body = {"client_ingress_id": "concurrent-readback", "message": "Read the original receipt."}
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(pool.map(lambda _: request(path, body), range(2)))
    assert sorted(code == 200 for code, _ in responses) == [False, True]
    assert len([row for row in store.messages(sid) if row["text"] == body["message"]]) == 1
    assert len([row for row in capture.read_text().splitlines() if json.loads(row)["method"] == "turn/steer"]) == 1


def test_proven_non_delivery_preserves_fifo_and_fresh_attempt_can_steer(ordinary):  # noqa: F811
    store, runtime, contexts, request, capture, *_ = ordinary
    sid, active, queued, _ = held_queue(ordinary)
    path = f"/api/chat/sessions/{sid}/queue/{queued}/steer"
    body = {"target_turn_id": active, "client_ingress_id": "not-attached"}
    with runtime.lock:
        adapter = runtime.adapters.pop(sid)
    try:
        # Hold across multiple 50ms queue-drain poll cycles while the active worker
        # is still running; the drain loop must not fail the live active Turn.
        deadline = time.monotonic() + 0.25
        while time.monotonic() < deadline:
            time.sleep(0.05)
        assert store.load_turn(sid, active)["status"] in {"starting", "running"}
        assert request(path, body)[1]["error_code"] == "live_steering_session_not_attached"
        assert [t["turn_id"] for t in store.queued_turns(sid)] == [queued]
    finally:
        with runtime.lock:
            runtime.adapters[sid] = adapter
    assert request(path, {**body, "client_ingress_id": "recovered"})[0] == 200
    assert request(path, body)[0] == 409
    assert store.load_turn(sid, queued)["_queue_steering"]["status"] == "delivered"


def test_queue_steering_revoked_scope_and_wrong_turn_leave_original_unchanged(ordinary):  # noqa: F811
    from loopx.capabilities.native_chat.project_context import ChatProjectContexts
    store, runtime, contexts, request, capture, *_ = ordinary
    sid, active, queued, _ = held_queue(ordinary)
    original = store.load_turn(sid, queued)
    path = f"/api/chat/sessions/{sid}/queue/{queued}/steer"
    assert request(path, {"target_turn_id": "wrong", "client_ingress_id": "wrong-target"})[0] == 409
    runtime.project_contexts = ChatProjectContexts([])
    before = capture.read_bytes()
    assert request(path, {"target_turn_id": active, "client_ingress_id": "revoked"})[0] == 400
    assert request(f"/api/chat/sessions/{sid}/queue")[0] == 400
    assert store.load_turn(sid, queued) == original and capture.read_bytes() == before


def test_managed_owner_instruction_queue_allows_edit_cancel_and_steer_while_non_owner_stays_blocked(ordinary, tmp_path, monkeypatch):  # noqa: F811
    from pathlib import Path
    from loopx.chat.store import _atomic_write_json
    from tests.control_plane.canonical_authority_fixture import promoted_create_fixture, isolate_sqlite_runtime

    (tmp_path / "provider").mkdir()
    isolate_sqlite_runtime(tmp_path / "provider", monkeypatch)
    registry, root, _ = promoted_create_fixture(tmp_path / "goal-source", provider="file")
    reg_payload = json.loads(Path(registry).read_text(encoding="utf-8"))
    goal_entry = next(g for g in reg_payload["goals"] if g["id"] == "goal-a")
    goal_entry.setdefault("coordination", {})["registered_agents"] = ["writer"]
    goal_entry["goal_instance_id"] = "inst-1"
    goal_entry["creation_operation_id"] = "create-1"
    goal_entry["status"] = "active"
    Path(registry).write_text(json.dumps(reg_payload), encoding="utf-8")
    workspace = str(Path(goal_entry["repo"]).resolve())
    store, runtime, contexts, request, capture, *_ = ordinary
    server = next(c.cell_contents for c in request.__closure__ if hasattr(c.cell_contents, "serve_forever"))
    server.registry_path, runtime.registry_path = registry, registry
    server.runtime_root_override = str(root)
    monkeypatch.setattr(runtime, "resume_session_queue", lambda **_: None)
    sid, active, initial_queued, _ = held_queue(ordinary)
    # Upgrade fixture session JSON to match a real managed_runtime Session binding so
    # GET /queue, POST /input, and POST /steer exercise full actor/executor/permission verification.
    from loopx.capabilities.native_chat.steward_managed_mode import managed_session_identity
    identity = managed_session_identity(runtime, goal_id="goal-a", agent_id="writer", workspace=Path(workspace))
    managed_session = {
        **store.load_session(sid),
        **identity,
        "session_mode": "managed_runtime",
        "goal_id": "goal-a",
        "managed_workspace_path": workspace,
        "agent_id": "codex",
        "executor_endpoint_id": "codex",
        "adapter_kind": "codex_app_server",
        "upstream_mode": "chat",
        "managed_permission_mode": "workspace_write",
    }
    managed_session.pop("project_context", None)
    _atomic_write_json(store._session_path(sid), managed_session, preserve_mode=True)

    def owner_req(op: str, **overrides) -> dict:
        actor = {
            "schema_version": "loopx_managed_session_actor_v0",
            "goal_id": "goal-a",
            "goal_instance_id": "inst-1",
            "session_id": sid,
            "agent_id": "writer",
            "workspace_path": workspace,
        }
        actor.update(overrides.pop("actor_overrides", {}))
        req = {
            "operation": "native_turn",
            "host": "codex-app-server",
            "work_kind": "owner_instruction",
            "turn_instance_id": f"managed-session.{op}",
            "todo_id": None,
            "validation_command": None,
            "executor_id": "codex",
            "permission_mode": "workspace_write",
            "actor": actor,
        }
        req.update(overrides)
        return req

    req_edit = owner_req("edit-1")
    turn_edit, created = store.create_queued_turn(
        sid,
        client_turn_id="managed.input.edit-1",
        origin="web",
        message="Original owner instruction.",
        managed_instruction=req_edit,
    )
    assert created

    req_cancel = owner_req("cancel-1")
    turn_cancel, _ = store.create_queued_turn(
        sid,
        client_turn_id="managed.input.cancel-1",
        origin="web",
        message="Cancel this owner instruction.",
        managed_instruction=req_cancel,
    )

    req_steer = owner_req("steer-1")
    turn_steer, _ = store.create_queued_turn(
        sid,
        client_turn_id="managed.input.steer-1",
        origin="web",
        message="Steer this owner instruction.",
        managed_instruction=req_steer,
    )

    # Drifted owner_instruction bindings must be rejected on steer.
    drift_cases = [
        ("drift-ws", "managed.input.drift-ws", owner_req("drift-ws", actor_overrides={"workspace_path": "/tmp/ws"})),
        ("drift-inst", "managed.input.drift-inst", owner_req("drift-inst", actor_overrides={"goal_instance_id": "inst-old"})),
        ("drift-goal", "managed.input.drift-goal", owner_req("drift-goal", actor_overrides={"goal_id": "goal-other"})),
        ("drift-agent", "managed.input.drift-agent", owner_req("drift-agent", actor_overrides={"agent_id": "other-agent"})),
        ("drift-sess", "managed.input.drift-sess", owner_req("drift-sess", actor_overrides={"session_id": "other-session"})),
        ("drift-exec", "managed.input.drift-exec", owner_req("drift-exec", executor_id="claude-code")),
        ("drift-perm", "managed.input.drift-perm", owner_req("drift-perm", permission_mode="unrestricted_explicit")),
        ("drift-extra-req", "managed.input.drift-extra-req", owner_req("drift-extra-req", extra_key="unexpected")),
        ("drift-extra-actor", "managed.input.drift-extra-actor", owner_req("drift-extra-actor", actor_overrides={"extra": "x"})),
        ("bad-cid", "plain.input.bad-cid", owner_req("bad-cid")),
    ]
    drifted_turns = []
    for label, client_id, drifted_req in drift_cases:
        drifted, _ = store.create_queued_turn(
            sid, client_turn_id=client_id, origin="web", message=f"Drifted {label}", managed_instruction=drifted_req,
        )
        drifted_turns.append((label, drifted))
    collab_null_turn, _ = store.create_queued_turn(
        sid, client_turn_id="managed.input.collab-null", origin="web",
        message="Drifted collab null", managed_instruction=owner_req("collab-null"),
    )
    _atomic_write_json(
        store._turn_path(sid, collab_null_turn["turn_id"]),
        {**collab_null_turn, "collaboration_request": None},
        preserve_mode=True,
    )
    drifted_turns.append(("drift-collab-null", collab_null_turn))

    # Non-owner loopx_execution items must remain non-mutable and non-steerable.
    turn_advance, _ = store.create_queued_turn(sid, client_turn_id="auto-advance", origin="web", message="Auto advance.")
    store.update_turn(
        sid,
        turn_advance["turn_id"],
        loopx_execution=True,
        loopx_request={"operation": "native_turn", "work_kind": "native_turn"},
    )
    turn_scheduled, _ = store.create_queued_turn(sid, client_turn_id="sched-1", origin="web", message="Scheduled task.")
    store.update_turn(
        sid,
        turn_scheduled["turn_id"],
        loopx_execution=True,
        loopx_request={"operation": "native_turn", "work_kind": "scheduled_task"},
    )
    turn_plain_loopx, _ = store.create_queued_turn(sid, client_turn_id="plain-loopx", origin="web", message="Loopx exec.")
    store.update_turn(sid, turn_plain_loopx["turn_id"], loopx_execution=True)

    # Verify GET /queue projection matches TS authority exactly.
    code, queue = request(f"/api/chat/sessions/{sid}/queue")
    assert code == 200
    allowed_by_id = {row["turn_id"]: row["input_mutation_allowed"] for row in queue["turns"]}
    assert allowed_by_id == {
        initial_queued: True,
        turn_edit["turn_id"]: True,
        turn_cancel["turn_id"]: True,
        turn_steer["turn_id"]: True,
        **{d["turn_id"]: True for _, d in drifted_turns},
        turn_advance["turn_id"]: False,
        turn_scheduled["turn_id"]: False,
        turn_plain_loopx["turn_id"]: False,
    }

    # Edit owner_instruction succeeds, updates queued turn record & turn-scoped view, preserves replay check.
    edit_path = f"/api/chat/sessions/{sid}/queue/{turn_edit['turn_id']}/input"
    edit_body = queue_input_body("edit", 0, "owner-edit-op", "Edited owner instruction.")
    code, edited = request(edit_path, edit_body)
    assert code == 200 and edited["input_revision"] == 1
    edited_turn = store.load_turn(sid, turn_edit["turn_id"])
    assert edited_turn["message"] == "Edited owner instruction."
    assert edited_turn["_queue_original_message"] == "Original owner instruction."
    assert not any(m.get("turn_id") == turn_edit["turn_id"] for m in store.messages(sid))
    queued_page = request(f"/api/chat/sessions/{sid}?turn_id={turn_edit['turn_id']}&message_limit=200")[1]["messages"]
    assert queued_page[0]["text"] == "Edited owner instruction."
    assert queued_page[0]["queue_input_revision"] == 1
    replayed, replay_created = store.create_queued_turn(
        sid,
        client_turn_id="managed.input.edit-1",
        origin="web",
        message="Original owner instruction.",
        managed_instruction=req_edit,
    )
    assert not replay_created and replayed["turn_id"] == turn_edit["turn_id"]

    # Cancel owner_instruction succeeds, marks interrupted, and removes from queue.
    cancel_path = f"/api/chat/sessions/{sid}/queue/{turn_cancel['turn_id']}/input"
    code, cancelled = request(cancel_path, queue_input_body("cancel", 0, "owner-cancel-op"))
    assert code == 200 and cancelled["input_revision"] == 1
    assert store.load_turn(sid, turn_cancel["turn_id"])["status"] == "interrupted"

    # Non-owner loopx_execution turns are strictly rejected with 409 for edit, cancel, and steer.
    for blocked_turn in (turn_advance, turn_scheduled, turn_plain_loopx):
        blocked_id = blocked_turn["turn_id"]
        code, err = request(f"/api/chat/sessions/{sid}/queue/{blocked_id}/input", queue_input_body("edit", 0, f"blk-e-{blocked_id}"))
        assert code == 409 and err["error_code"] == "queue_mutation_source_unavailable"
        code, err = request(f"/api/chat/sessions/{sid}/queue/{blocked_id}/input", queue_input_body("cancel", 0, f"blk-c-{blocked_id}"))
        assert code == 409 and err["error_code"] == "queue_mutation_source_unavailable"
        code, err = request(f"/api/chat/sessions/{sid}/queue/{blocked_id}/steer", {
            "target_turn_id": active, "client_ingress_id": f"blk-s-{blocked_id}",
        })
        assert code == 409 and err["error_code"] == "queue_steering_source_unavailable"

    # Drifted owner_instruction bindings are strictly rejected with 409 on steer.
    for label, drifted in drifted_turns:
        code, err = request(f"/api/chat/sessions/{sid}/queue/{drifted['turn_id']}/steer", {
            "target_turn_id": active, "client_ingress_id": f"drift-s-{label}",
        })
        assert code == 409 and err["error_code"] == "queue_steering_source_unavailable", (label, code, err)

    # Matching managed_runtime owner_instruction steers cleanly into the active turn.
    code, steered = request(f"/api/chat/sessions/{sid}/queue/{turn_steer['turn_id']}/steer", {
        "target_turn_id": active, "client_ingress_id": "owner-steer-op",
    })
    assert code == 200 and steered["status"] == "delivered"
    assert store.load_turn(sid, turn_steer["turn_id"])["status"] == "completed"

    # Already-delivered steering replays idempotently even after session binding drifts,
    # while session binding drifts (loopx_tools, loopx_mode, upstream_mode, missing identities)
    # fail closed in canonical TS plan_queued_chat_steering.
    from loopx.control_plane import chat_turn_acceptance as cta_mod
    saved_session = store.load_session(sid)
    _atomic_write_json(
        store._session_path(sid),
        {**saved_session, "managed_permission_mode": "unrestricted_explicit"},
        preserve_mode=True,
    )
    code, replayed_steer = request(f"/api/chat/sessions/{sid}/queue/{turn_steer['turn_id']}/steer", {
        "target_turn_id": active, "client_ingress_id": "owner-steer-op",
    })
    assert code == 200 and replayed_steer["status"] == "delivered"
    _atomic_write_json(store._session_path(sid), saved_session, preserve_mode=True)

    active_turn_obj = store.load_turn(sid, active)
    base_turn = store.load_turn(sid, turn_edit["turn_id"])
    for label, session_patch in (
        ("loopx_tools", {"loopx_tools": True}),
        ("loopx_mode", {"loopx_mode": {"enabled": True}}),
        ("upstream_mode", {"upstream_mode": "goal"}),
        ("missing_agent", {"agent_id": None}),
        ("missing_goal", {"goal_id": None}),
        ("missing_managed_agent", {"managed_agent_id": None}),
    ):
        plan = cta_mod.plan_queued_chat_steering(
            {**saved_session, **session_patch},
            base_turn,
            active_turn_obj,
            None,
            ingress_id=f"ing-{label}",
            operation_id=f"op-{label}",
            target=active,
            phase="prepare",
        )
        assert plan == {"action": "reject", "error_code": "queue_steering_source_unavailable"}, label

    # Strict Python facade decode rejects empty, duplicate, non-list, non-string, and non-subset outputs.
    from loopx.chat import ingress_queue as iq_mod
    for bad_payload in (
        {"turns": [{"turn_id": "t1"}], "input_mutation_allowed_ids": [""]},
        {"turns": [{"turn_id": "t1"}], "input_mutation_allowed_ids": ["t1", "t1"]},
        {"turns": [{"turn_id": "t1"}], "input_mutation_allowed_ids": ["other"]},
        {"turns": [{"turn_id": "t1"}, {"turn_id": "t1"}], "input_mutation_allowed_ids": []},
    ):
        with monkeypatch.context() as patch:
            patch.setattr(iq_mod, "chat_store_transact", lambda *_a, _p=bad_payload, **_kw: _p)
            with pytest.raises(ValueError, match="chat queue selection result has invalid"):
                iq_mod.queued_turns_with_mutation_allowed(store, sid)

    for bad_select in (
        "not-a-mapping",
        {"turn_ids": "t1", "input_mutation_allowed_ids": []},
        {"turn_ids": [""], "input_mutation_allowed_ids": []},
        {"turn_ids": ["t1", "t1"], "input_mutation_allowed_ids": []},
        {"turn_ids": ["t1"], "input_mutation_allowed_ids": "t1"},
        {"turn_ids": ["t1"], "input_mutation_allowed_ids": [123]},
        {"turn_ids": ["t1"], "input_mutation_allowed_ids": [""]},
        {"turn_ids": ["t1"], "input_mutation_allowed_ids": ["t1", "t1"]},
        {"turn_ids": ["t1"], "input_mutation_allowed_ids": ["other"]},
    ):
        with monkeypatch.context() as patch:
            patch.setattr(cta_mod, "effect_runtime_result", lambda *_a, _p=bad_select, **_kw: _p)
            with pytest.raises(ValueError, match="chat queue selection result has invalid"):
                cta_mod.select_queued_chat_turns((), None)

    # Closed session reports input_mutation_allowed: False from the TS queue selector.
    orig_status = store.load_session(sid)["status"]
    store.update_session(sid, status="closed")
    code, closed_queue = request(f"/api/chat/sessions/{sid}/queue")
    assert code == 200
    assert closed_queue["turns"] and all(row["input_mutation_allowed"] is False for row in closed_queue["turns"])
    store.update_session(sid, status=orig_status)

    # Release the active turn and verify the edited owner_instruction is claimed with new text,
    # while the cancelled and steered owner_instructions are never claimed.
    runtime.interrupt_turn(session_id=sid, turn_id=active)
    runtime.wait_for_turn(session_id=sid, turn_id=active, timeout_sec=10)
    claimed_turns = []
    while (next_turn := store.claim_next_queued_turn(sid, host_claim_id="test-owner-claim")) is not None:
        claimed_turns.append((next_turn["turn_id"], next_turn["message"]))
        store.release_active_turn(sid, next_turn["turn_id"])
    claimed_by_id = dict(claimed_turns)
    assert claimed_by_id.get(turn_edit["turn_id"]) == "Edited owner instruction."
    assert turn_cancel["turn_id"] not in claimed_by_id
    assert turn_steer["turn_id"] not in claimed_by_id


def test_local_queued_image_is_steered_once_without_losing_its_original_message(ordinary):  # noqa: F811
    store, _, _, request, capture, *_ = ordinary
    image = {"id": "one", "name": "one.png", "mime_type": "image/png",
             "size": 3, "data_url": "data:image/png;base64,AQID"}
    sid, active, queued, original = held_queue(ordinary, attachments=[image])
    path = f"/api/chat/sessions/{sid}/queue/{queued}/steer"
    operation = {"target_turn_id": active, "client_ingress_id": "image"}
    assert request(path, {**operation, "target_turn_id": "stale"})[0] == 409
    assert store.queued_turns(sid)[0]["attachments"] == [image]
    for _ in range(2):
        status, result = request(path, operation)
        assert status == 200 and result["status"] == "delivered", result
    rows = [json.loads(row) for row in capture.read_text().splitlines()]
    assert [row["method"] for row in rows if row["method"] in ("turn/start", "turn/steer")] == ["turn/start", "turn/steer"]
    steer, = [row["params"] for row in rows if row["method"] == "turn/steer"]
    assert steer["input"] == [{"type": "text", "text": original["message"]},
                              {"type": "image", "detail": "auto", "url": image["data_url"]}]
    assert store.load_turn(sid, queued)["status"] == "completed"
    attachment_messages = [m for m in store.messages(sid) if m.get("attachments")]
    assert len(attachment_messages) == 1
    assert attachment_messages[0]["turn_id"] == active
    assert [
        {k: v for k, v in item.items() if k != "id"}
        for item in attachment_messages[0]["attachments"]
    ] == [{k: v for k, v in image.items() if k != "id"}]
    steered_events = [e for e in store.events_after(sid, active, None) if e["kind"] == "turn.steered"]
    assert len(steered_events) == 1
    assert steered_events[0]["payload"]["queued_turn_id"] == queued
    assert steered_events[0]["payload"]["message_id"] == attachment_messages[0]["message_id"]


def test_document_queue_is_preserved_when_native_steering_accepts_only_images(ordinary):  # noqa: F811
    import base64
    store, runtime, contexts, request, capture, *_ = ordinary
    data = b"# Original attachment\n"
    attachment = {"id": "original-note", "name": "note.md", "mime_type": "text/markdown",
        "size": len(data), "data_url": "data:text/markdown;base64," + base64.b64encode(data).decode()}
    sid, active, queued, _ = held_queue(ordinary, attachments=[attachment])
    original = store.load_turn(sid, queued)
    code, error = request(f"/api/chat/sessions/{sid}/queue/{queued}/steer", {
        "target_turn_id": active, "client_ingress_id": "text-only"})
    assert code == 409 and error["error_code"] == "queue_steering_attachments_unavailable"
    assert store.load_turn(sid, queued) == original
    assert store.queued_turns(sid)[0]["attachments"] == [attachment]


def test_peer_queue_cannot_bypass_its_original_collaboration_execution(ordinary):  # noqa: F811
    store, runtime, contexts, request, capture, *_ = ordinary
    sid, active, queued, _ = held_queue(ordinary)
    peer, _ = store.create_queued_turn(sid, client_turn_id="peer", message="Original peer work", origin="peer")
    before = capture.read_bytes()
    code, error = request(f"/api/chat/sessions/{sid}/queue/{peer['turn_id']}/steer", {
        "target_turn_id": active, "client_ingress_id": "cannot-adopt-peer"})
    assert code == 409 and error["error_code"] == "queue_steering_source_unavailable"
    assert store.load_turn(sid, peer["turn_id"]) == peer and capture.read_bytes() == before


def test_queue_steering_reservation_fences_concurrent_automatic_claim(ordinary, monkeypatch):  # noqa: F811
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event
    store, runtime, contexts, request, capture, *_ = ordinary
    sid, active, queued, _ = held_queue(ordinary)
    entered, proceed = Event(), Event()
    native = runtime.steer_active_turn

    def pause(**kwargs):
        entered.set()
        assert proceed.wait(5)
        return native(**kwargs)

    monkeypatch.setattr(runtime, "steer_active_turn", pause)
    with ThreadPoolExecutor(max_workers=2) as pool:
        steering = pool.submit(request, f"/api/chat/sessions/{sid}/queue/{queued}/steer",
            {"target_turn_id": active, "client_ingress_id": "concurrent"})
        assert entered.wait(5)
        consumer = pool.submit(store.claim_next_queued_turn, sid)
        assert not consumer.done()
        proceed.set()
        assert steering.result(timeout=10)[0] == 200
        assert consumer.result(timeout=10) is None
    runtime.wait_for_turn(session_id=sid, turn_id=active, timeout_sec=10)
    assert store.load_turn(sid, queued)["status"] == "completed"
    starts = [json.loads(line) for line in capture.read_text().splitlines() if json.loads(line)["method"] == "turn/start"]
    assert len(starts) == 1


def test_native_ack_survives_queue_settlement_failure_without_resending(ordinary, monkeypatch):  # noqa: F811
    store, runtime, contexts, request, capture, *_ = ordinary
    sid, active, queued, _ = held_queue(ordinary)
    write = store.write_queue_steering

    def fail_commit(sid, turn, plan):
        if plan["action"] == "complete":
            raise OSError("settlement write unavailable")
        return write(sid, turn, plan)

    path = f"/api/chat/sessions/{sid}/queue/{queued}/steer"
    body = {"target_turn_id": active, "client_ingress_id": "recover-commit"}
    with monkeypatch.context() as patch:
        patch.setattr(store, "write_queue_steering", fail_commit)
        assert request(path, body)[0] == 503
    runtime.wait_for_turn(session_id=sid, turn_id=active, timeout_sec=10)
    assert store.queued_turns(sid) == []
    assert request(path, body)[0] == 200
    rows = [json.loads(line) for line in capture.read_text().splitlines()]
    assert len([r for r in rows if r["method"] == "turn/steer"]) == 1
    assert len([r for r in rows if r["method"] == "turn/start"]) == 1


def test_browser_queue_preserves_active_turn_then_delivers_fifo_once(ordinary):  # noqa: F811
    store, runtime, contexts, request, capture, _fake, _workspace = ordinary
    sid = request("/api/chat/sessions", {"context_kind": "project",
                  "project_ref": contexts.available()[0]["project_ref"]})[1]["session_id"]
    first = request(f"/api/chat/sessions/{sid}/turns",
                    {"message": "wait for steer", "client_turn_id": "first"})[1]
    path = f"/api/chat/sessions/{sid}/turns"
    # Omitting the new intent preserves the original busy rejection.
    code, rejected = request(path, {"message": "not accepted", "client_turn_id": "direct"})
    assert code == 409 and rejected["active_turn_id"] == first["turn_id"]
    body = {"message": "Check the second source.", "client_turn_id": "next", "delivery": "queue"}
    code, queued = request(path, body)
    assert code == 202 and queued["status"] == "queued"
    assert store.load_session(sid)["active_turn_id"] == first["turn_id"]
    replay = request(path, body)[1]
    assert replay["turn_id"] == queued["turn_id"] and not replay["created"]
    third = request(path, {"message": "Check the third source.", "client_turn_id": "third", "delivery": "queue"})[1]
    assert third["status"] == "queued"
    assert [row["text"] for row in store.messages(sid) if row["role"] == "user"] == ["wait for steer"]
    assert [row["turn_id"] for row in request(f"/api/chat/sessions/{sid}/queue")[1]["turns"]] == [
        queued["turn_id"], third["turn_id"],
    ]
    # Release only the synthetic first worker, then observe the real FIFO owner.
    runtime.steer_active_turn(session_id=sid, expected_turn_id=first["turn_id"],
                              client_ingress_id="release-fixture", message="Complete this check.")
    assert runtime.wait_for_turn(session_id=sid, turn_id=first["turn_id"], timeout_sec=10)["status"] == "completed"
    assert runtime.wait_for_turn(session_id=sid, turn_id=queued["turn_id"], timeout_sec=10)["status"] == "completed"
    assert runtime.wait_for_turn(session_id=sid, turn_id=third["turn_id"], timeout_sec=10)["status"] == "completed"
    assert request(path, body)[1]["turn_id"] == queued["turn_id"]
    packets = [json.loads(line) for line in capture.read_text().splitlines()]
    starts = [row for row in packets if row["method"] == "turn/start"]
    assert len(starts) == 3
    assert starts[1]["params"]["input"][0]["text"].endswith(body["message"] + CHAT_RESPONSE_EXAMPLE_SUFFIX)
    assert starts[2]["params"]["input"][0]["text"].endswith("Check the third source." + CHAT_RESPONSE_EXAMPLE_SUFFIX)
    assert [row["text"] for row in store.messages(sid) if row["role"] == "user"] == [
        "wait for steer", "Complete this check.", body["message"], "Check the third source.",
    ]
    assert [(row["role"], row["turn_id"]) for row in store.messages(sid)] == [
        ("user", first["turn_id"]),
        ("user", first["turn_id"]),
        ("agent", first["turn_id"]),
        ("user", queued["turn_id"]),
        ("agent", queued["turn_id"]),
        ("user", third["turn_id"]),
        ("agent", third["turn_id"]),
    ]
    assert len(store.list_sessions()) == 1


@pytest.mark.parametrize("delivery", [True, "steer", "direct", [], {}])
def test_queue_intent_rejects_unknown_delivery_before_effects(ordinary, delivery):  # noqa: F811
    store, _runtime, contexts, request, _capture, _fake, _workspace = ordinary
    sid = request("/api/chat/sessions", {"context_kind": "project",
                  "project_ref": contexts.available()[0]["project_ref"]})[1]["session_id"]
    code, rejected = request(f"/api/chat/sessions/{sid}/turns", {
        "message": "Do not dispatch.", "client_turn_id": "invalid", "delivery": delivery,
    })
    assert code == 400 and rejected["delivery_state"] == "not_delivered"
    assert store.messages(sid) == [] and store.queued_turns(sid) == []


def test_queue_capacity_failure_is_a_confirmed_non_delivery(ordinary, monkeypatch):  # noqa: F811
    store, runtime, contexts, request, _capture, _fake, _workspace = ordinary
    sid = request("/api/chat/sessions", {"context_kind": "project",
                  "project_ref": contexts.available()[0]["project_ref"]})[1]["session_id"]

    def full(**_):
        raise RuntimeError("session_queue_full")

    monkeypatch.setattr(runtime, "enqueue_turn", full)
    code, rejected = request(f"/api/chat/sessions/{sid}/turns", {
        "message": "Keep the draft.", "client_turn_id": "full", "delivery": "queue",
    })
    assert code == 429 and rejected["error_code"] == "session_queue_full"
    assert rejected["delivery_state"] == "not_delivered" and rejected["turn_replay_safe"]
    assert store.messages(sid) == []


def test_web_queue_cannot_reuse_a_revoked_project_grant(ordinary):  # noqa: F811
    from loopx.capabilities.native_chat.project_context import ChatProjectContexts

    store, runtime, contexts, request, capture, _fake, _workspace = ordinary
    sid = request("/api/chat/sessions", {"context_kind": "project",
                  "project_ref": contexts.available()[0]["project_ref"]})[1]["session_id"]
    before = capture.read_bytes()
    runtime.project_contexts = ChatProjectContexts([])
    code, rejected = request(f"/api/chat/sessions/{sid}/turns", {
        "message": "Do not dispatch.", "client_turn_id": "revoked", "delivery": "queue",
    })
    assert code == 400 and rejected["delivery_state"] == "not_delivered"
    assert store.messages(sid) == [] and store.queued_turns(sid) == []
    assert capture.read_bytes() == before
