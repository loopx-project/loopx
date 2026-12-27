"""Integration tests for deferred queued-message writes through Python I/O and TS owners."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from loopx.capabilities.manager_context.chat_history import (
    order_legacy_queued_messages,
    page_chat_messages,
)
from loopx.capabilities.manager_context.roundtrip import project_chat_session_snapshot
from loopx.capabilities.native_chat.queued_admission import record_steering_delivery
from loopx.chat.journal import CachedJournalRows
from loopx.chat.store import CHAT_MESSAGE_SCHEMA_VERSION, ChatSessionStore


def _make_store_and_session(tmp_path: Path) -> tuple[ChatSessionStore, str]:
    store = ChatSessionStore(tmp_path / "runtime", startup_maintenance=False)
    session = store.create_session(
        goal_id="goal-order",
        agent_id="codex",
        adapter_kind="codex_app_server",
        upstream_thread_id="thread-order",
    )
    return store, str(session["session_id"])


def _row(message_id: str, role: str, turn_id: str | None, text: str) -> dict[str, object]:
    return {
        "schema_version": CHAT_MESSAGE_SCHEMA_VERSION,
        "message_id": message_id,
        "turn_id": turn_id,
        "role": role,
        "text": text,
        "created_at": "2026-12-25T00:00:00Z",
    }


def _read_journal(store: ChatSessionStore, session_id: str) -> list[dict[str, object]]:
    path = store._session_dir(session_id) / "messages.jsonl"
    if not path.exists():
        return []
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def test_queued_turn_defers_user_write_until_dequeue_for_exact_order(tmp_path: Path) -> None:
    store, sid = _make_store_and_session(tmp_path)
    t1, _ = store.create_turn(sid, client_turn_id="t1", message="First request", origin="web")
    t1_id = str(t1["turn_id"])
    t2, _ = store.create_queued_turn(sid, client_turn_id="t2", message="Second queued request", origin="web")
    t2_id = str(t2["turn_id"])

    assert [(row["role"], row["turn_id"]) for row in _read_journal(store, sid)] == [("user", t1_id)]
    assert [row["turn_id"] for row in store.queued_turns(sid)] == [t2_id]

    store.append_message(sid, role="agent", text="First reply", turn_id=t1_id)
    store.update_turn(sid, t1_id, status="completed")
    store.release_active_turn(sid, t1_id)

    claimed = store.claim_next_queued_turn(sid)
    assert claimed is not None and claimed["turn_id"] == t2_id
    store.append_message(sid, role="agent", text="Second reply", turn_id=t2_id)
    store.update_turn(sid, t2_id, status="completed")
    store.release_active_turn(sid, t2_id)

    journal = _read_journal(store, sid)
    assert [(row["role"], row["turn_id"], row["text"]) for row in journal] == [
        ("user", t1_id, "First request"),
        ("agent", t1_id, "First reply"),
        ("user", t2_id, "Second queued request"),
        ("agent", t2_id, "Second reply"),
    ]
    assert journal[2]["message_id"] == f"queue.{t2_id}"


def test_edit_then_dequeue_writes_only_final_text_once_with_revision(tmp_path: Path) -> None:
    store, sid = _make_store_and_session(tmp_path)
    t1, _ = store.create_turn(sid, client_turn_id="t1", message="First request", origin="web")
    t1_id = str(t1["turn_id"])
    t2, _ = store.create_queued_turn(sid, client_turn_id="t2", message="Draft one", origin="web")
    t2_id = str(t2["turn_id"])

    store.mutate_queued_input(
        sid,
        t2_id,
        {"action": "edit", "expected_revision": 0, "operation_id": "edit-1", "message": "Draft two"},
    )
    store.mutate_queued_input(
        sid,
        t2_id,
        {"action": "edit", "expected_revision": 1, "operation_id": "edit-2", "message": "Final edited draft"},
    )
    assert [(row["role"], row["turn_id"]) for row in _read_journal(store, sid)] == [("user", t1_id)]

    preview = project_chat_session_snapshot(
        tmp_path / "runtime",
        store,
        sid,
        registry=tmp_path / "registry.json",
        message_limit=200,
        turn_id=t2_id,
    )
    assert len(preview["messages"]) == 1
    assert preview["messages"][0]["text"] == "Final edited draft"
    assert preview["messages"][0]["queue_input_revision"] == 2

    store.append_message(sid, role="agent", text="First reply", turn_id=t1_id)
    store.update_turn(sid, t1_id, status="completed")
    store.release_active_turn(sid, t1_id)

    claimed = store.claim_next_queued_turn(sid)
    assert claimed is not None and claimed["message"] == "Final edited draft"
    journal = _read_journal(store, sid)
    assert [(row["role"], row["turn_id"], row["text"]) for row in journal] == [
        ("user", t1_id, "First request"),
        ("agent", t1_id, "First reply"),
        ("user", t2_id, "Final edited draft"),
    ]
    assert journal[2]["queue_input_revision"] == 2


def test_cancel_queued_turn_never_writes_to_messages_jsonl(tmp_path: Path) -> None:
    store, sid = _make_store_and_session(tmp_path)
    t1, _ = store.create_turn(sid, client_turn_id="t1", message="First request", origin="web")
    t1_id = str(t1["turn_id"])
    t2, _ = store.create_queued_turn(sid, client_turn_id="t2", message="Cancel me", origin="web")
    t2_id = str(t2["turn_id"])
    t3, _ = store.create_queued_turn(sid, client_turn_id="t3", message="Keep me", origin="web")
    t3_id = str(t3["turn_id"])

    store.mutate_queued_input(
        sid,
        t2_id,
        {"action": "cancel", "expected_revision": 0, "operation_id": "cancel-2"},
    )
    store.append_message(sid, role="agent", text="First reply", turn_id=t1_id)
    store.update_turn(sid, t1_id, status="completed")
    store.release_active_turn(sid, t1_id)

    claimed = store.claim_next_queued_turn(sid)
    assert claimed is not None and claimed["turn_id"] == t3_id
    store.append_message(sid, role="agent", text="Third reply", turn_id=t3_id)

    journal = _read_journal(store, sid)
    assert all(row.get("turn_id") != t2_id for row in journal)
    assert [(row["role"], row["turn_id"]) for row in journal] == [
        ("user", t1_id),
        ("agent", t1_id),
        ("user", t3_id),
        ("agent", t3_id),
    ]


def test_steer_deferred_queued_turn_persists_once_and_preserves_legacy_dedup(tmp_path: Path) -> None:
    store, sid = _make_store_and_session(tmp_path)
    t1, _ = store.create_turn(sid, client_turn_id="t1", message="Active request", origin="web")
    t1_id = str(t1["turn_id"])
    t2, _ = store.create_queued_turn(sid, client_turn_id="t2", message="Original queued", origin="web")
    t2_id = str(t2["turn_id"])
    store.mutate_queued_input(
        sid,
        t2_id,
        {"action": "edit", "expected_revision": 0, "operation_id": "edit-t2", "message": "Edited steer"},
    )
    store.create_ingress_receipt(
        sid,
        client_ingress_id="steer-t2",
        mode="live_steering",
        message="Edited steer",
        expected_turn_id=t1_id,
    )
    for _ in range(2):
        record_steering_delivery(
            store,
            session_id=sid,
            turn_id=t1_id,
            ingress_id="steer-t2",
            message="Edited steer",
            queued_turn_id=t2_id,
            origin="web",
        )

    journal = _read_journal(store, sid)
    assert [(row["role"], row["turn_id"], row["text"]) for row in journal] == [
        ("user", t1_id, "Active request"),
        ("user", t1_id, "Edited steer"),
    ]
    events = [row for row in store.events_after(sid, t1_id, None) if row["kind"] == "turn.steered"]
    assert len(events) == 1
    assert events[0]["payload"]["queued_turn_id"] == t2_id
    assert events[0]["payload"]["message_id"] == journal[1]["message_id"]

    legacy, _ = store.create_queued_turn(sid, client_turn_id="t3", message="Legacy queued", origin="web")
    legacy_id = str(legacy["turn_id"])
    store.append_message(sid, role="user", text="Legacy queued", turn_id=legacy_id, origin="web", message_id=f"legacy.{legacy_id}")
    store.create_ingress_receipt(sid, client_ingress_id="steer-legacy", mode="live_steering", message="Legacy queued", expected_turn_id=t1_id)
    record_steering_delivery(store, session_id=sid, turn_id=t1_id, ingress_id="steer-legacy", message="Legacy queued", queued_turn_id=legacy_id, origin="web")
    legacy_rows = [row for row in _read_journal(store, sid) if row["text"] == "Legacy queued"]
    assert len(legacy_rows) == 1 and legacy_rows[0]["message_id"] == f"legacy.{legacy_id}"


def test_claim_retry_and_reserved_cancel_preserve_single_user_row(
    tmp_path: Path,
) -> None:
    store, sid = _make_store_and_session(tmp_path)
    t2, _ = store.create_queued_turn(sid, client_turn_id="t2", message="Recover once", origin="web")
    t2_id = str(t2["turn_id"])
    # Simulate a crash right after append_message landed in messages.jsonl while
    # the queued Turn record was not yet marked running; TS claim must replay
    # without duplicating the user row.
    store.append_message(
        sid,
        message_id=f"queue.{t2_id}",
        role="user",
        turn_id=t2_id,
        text="Recover once",
        origin="web",
    )
    reopened = ChatSessionStore(tmp_path / "runtime", startup_maintenance=False)
    claimed = reopened.claim_next_queued_turn(sid, host_claim_id="host-1")
    assert claimed is not None and claimed["turn_id"] == t2_id
    assert [row["message_id"] for row in _read_journal(reopened, sid)] == [f"queue.{t2_id}"]

    t3, _ = reopened.create_queued_turn(sid, client_turn_id="t3", message="Race cancel", origin="web")
    t3_id = str(t3["turn_id"])
    t4, _ = reopened.create_queued_turn(sid, client_turn_id="t4", message="After crash cancel", origin="web")
    t4_id = str(t4["turn_id"])
    reopened.release_active_turn(sid, t2_id)
    reopened.update_turn(sid, t2_id, status="completed")
    # Simulate a crash right after _queue_mutation was persisted and before the
    # mutation completed/cleared. Claiming WITHOUT retrying operation_id must
    # finalize the orphaned cancel receipt and unblock t4 without writing t3.
    t3_path = reopened._turn_path(sid, t3_id)
    raw_t3 = json.loads(t3_path.read_text(encoding="utf-8"))
    raw_t3["_queue_mutation"] = {
        "action": "cancel",
        "expected_revision": 0,
        "input_revision": 1,
        "operation_id": "cancel-race",
    }
    t3_path.write_text(json.dumps(raw_t3), encoding="utf-8")
    claimed_t4 = reopened.claim_next_queued_turn(sid)
    assert claimed_t4 is not None and claimed_t4["turn_id"] == t4_id
    reloaded_t3 = reopened.load_turn(sid, t3_id)
    assert reloaded_t3 is not None
    assert reloaded_t3["status"] == "interrupted"
    assert "_queue_mutation" not in reloaded_t3
    assert reloaded_t3["input_revision"] == 1
    assert any(op.get("operation_id") == "cancel-race" for op in reloaded_t3.get("_queue_operations", []))
    assert all(row.get("turn_id") != t3_id for row in _read_journal(reopened, sid))
    assert [row["turn_id"] for row in _read_journal(reopened, sid) if row.get("role") == "user"] == [t2_id, t4_id]

    assert reopened.mutate_queued_input(
        sid,
        t3_id,
        {"action": "cancel", "expected_revision": 0, "operation_id": "cancel-race"},
    )["status"] == "applied"
    reopened.release_active_turn(sid, t4_id)
    reopened.update_turn(sid, t4_id, status="completed")
    assert reopened.claim_next_queued_turn(sid) is None
    assert all(row.get("turn_id") != t3_id for row in _read_journal(reopened, sid))


def test_crash_orphaned_edit_mutation_recovers_in_fifo_order_without_retry(
    tmp_path: Path,
) -> None:
    store, sid = _make_store_and_session(tmp_path)
    t1, _ = store.create_queued_turn(sid, client_turn_id="edit-head", message="Draft head", origin="web")
    t1_id = str(t1["turn_id"])
    t2, _ = store.create_queued_turn(sid, client_turn_id="next-after-edit", message="Second item", origin="web")
    t2_id = str(t2["turn_id"])

    t1_path = store._turn_path(sid, t1_id)
    raw_t1 = json.loads(t1_path.read_text(encoding="utf-8"))
    raw_t1["_queue_mutation"] = {
        "action": "edit",
        "expected_revision": 0,
        "input_revision": 1,
        "operation_id": "edit-crash",
        "message": "Edited head",
    }
    t1_path.write_text(json.dumps(raw_t1), encoding="utf-8")

    reopened = ChatSessionStore(tmp_path / "runtime", startup_maintenance=False)
    claimed_t1 = reopened.claim_next_queued_turn(sid, host_claim_id="host-edit-1")
    assert claimed_t1 is not None
    assert claimed_t1["turn_id"] == t1_id
    assert claimed_t1["message"] == "Edited head"
    assert claimed_t1["input_revision"] == 1
    assert "_queue_mutation" not in claimed_t1
    journal = _read_journal(reopened, sid)
    assert [(row["turn_id"], row["text"], row.get("queue_input_revision")) for row in journal] == [
        (t1_id, "Edited head", 1),
    ]
    assert reopened.mutate_queued_input(
        sid,
        t1_id,
        {"action": "edit", "expected_revision": 0, "operation_id": "edit-crash", "message": "Edited head"},
    )["status"] == "applied"

    reopened.release_active_turn(sid, t1_id)
    reopened.update_turn(sid, t1_id, status="completed")
    claimed_t2 = reopened.claim_next_queued_turn(sid, host_claim_id="host-edit-2")
    assert claimed_t2 is not None and claimed_t2["turn_id"] == t2_id


def test_pending_projection_rejects_empty_and_malformed_attachments_and_uploads(
    tmp_path: Path,
) -> None:
    store, sid = _make_store_and_session(tmp_path)
    for idx, bad_att in enumerate(([{}], ["bad-item"], {"name": "legacy"}, "persisted.txt")):
        queued, _ = store.create_queued_turn(
            sid,
            client_turn_id=f"bad-att-{idx}",
            message=f"Bad attachment {idx}",
            origin="web",
        )
        qid = str(queued["turn_id"])
        turn_path = store._turn_path(sid, qid)
        raw_turn = json.loads(turn_path.read_text(encoding="utf-8"))
        raw_turn["attachments"] = bad_att
        turn_path.write_text(json.dumps(raw_turn), encoding="utf-8")

        preview = project_chat_session_snapshot(
            tmp_path / "runtime",
            store,
            sid,
            registry=tmp_path / "registry.json",
            message_limit=200,
            turn_id=qid,
        )
        assert preview["messages"] == []

    # Empty/malformed uploads are dropped from pending projection while valid uploads stay.
    for idx, bad_uploads in enumerate(
        (
            [{}],
            [
                {
                    "id": "b" * 32,
                    "name": "bad.txt",
                    "mime_type": "text/plain",
                    "size": 0,
                    "download_url": f"/api/chat/sessions/{sid}/uploads/{'b' * 32}",
                }
            ],
        )
    ):
        bad_up, _ = store.create_queued_turn(
            sid, client_turn_id=f"bad-up-{idx}", message="Bad upload", origin="web"
        )
        bad_up_id = str(bad_up["turn_id"])
        bad_up_path = store._turn_path(sid, bad_up_id)
        raw_bad_up = json.loads(bad_up_path.read_text(encoding="utf-8"))
        raw_bad_up["uploads"] = bad_uploads
        bad_up_path.write_text(json.dumps(raw_bad_up), encoding="utf-8")
        bad_up_preview = project_chat_session_snapshot(
            tmp_path / "runtime",
            store,
            sid,
            registry=tmp_path / "registry.json",
            message_limit=200,
            turn_id=bad_up_id,
        )
        assert len(bad_up_preview["messages"]) == 1
        assert "uploads" not in bad_up_preview["messages"][0]

    upload_id = "a" * 32
    valid_upload = {
        "id": upload_id,
        "name": "note.txt",
        "mime_type": "text/plain",
        "size": 12,
        "download_url": f"/api/chat/sessions/{sid}/uploads/{upload_id}",
    }
    good_up, _ = store.create_queued_turn(sid, client_turn_id="good-up", message="Good upload", origin="web")
    good_up_id = str(good_up["turn_id"])
    good_up_path = store._turn_path(sid, good_up_id)
    raw_good_up = json.loads(good_up_path.read_text(encoding="utf-8"))
    raw_good_up["uploads"] = [valid_upload]
    good_up_path.write_text(json.dumps(raw_good_up), encoding="utf-8")
    good_up_preview = project_chat_session_snapshot(
        tmp_path / "runtime",
        store,
        sid,
        registry=tmp_path / "registry.json",
        message_limit=200,
        turn_id=good_up_id,
    )
    assert len(good_up_preview["messages"]) == 1
    assert good_up_preview["messages"][0]["uploads"] == [valid_upload]


def test_ts_history_projection_preserves_cached_identity_and_pages_legacy_logs(tmp_path: Path) -> None:
    clean = CachedJournalRows(
        [_row("u1", "user", "t1", "q1"), _row("a1", "agent", "t1", "r1")],
        journal_sha256=b"clean-digest",
    )
    assert order_legacy_queued_messages(clean) is clean

    store, sid = _make_store_and_session(tmp_path)
    t1, _ = store.create_turn(sid, client_turn_id="t1", message="First question", origin="web")
    t1_id = str(t1["turn_id"])
    t2, _ = store.create_queued_turn(sid, client_turn_id="t2", message="Second question", origin="web")
    t2_id = str(t2["turn_id"])
    store.append_message(sid, role="user", text="Second question", turn_id=t2_id, origin="web", message_id="legacy-u2")
    store.append_message(sid, role="agent", text="First reply", turn_id=t1_id, message_id="legacy-a1")
    store.append_message(sid, role="agent", text="Second reply", turn_id=t2_id, message_id="legacy-a2")

    page1 = project_chat_session_snapshot(tmp_path / "runtime", store, sid, registry=tmp_path / "registry.json", message_limit=2)
    assert [(row["role"], row["turn_id"]) for row in page1["messages"]] == [("user", t1_id), ("agent", t1_id)]
    page2 = project_chat_session_snapshot(
        tmp_path / "runtime", store, sid, registry=tmp_path / "registry.json",
        message_limit=2, message_cursor=page1["message_page"]["next_cursor"],
    )
    assert [(row["role"], row["turn_id"]) for row in page2["messages"]] == [("user", t2_id), ("agent", t2_id)]

    tail_last = project_chat_session_snapshot(tmp_path / "runtime", store, sid, registry=tmp_path / "registry.json", message_limit=2, message_order="tail")
    assert [(row["role"], row["turn_id"]) for row in tail_last["messages"]] == [("user", t2_id), ("agent", t2_id)]
    tail_prev = project_chat_session_snapshot(
        tmp_path / "runtime", store, sid, registry=tmp_path / "registry.json",
        message_limit=2, message_order="tail", message_cursor=tail_last["message_page"]["prev_cursor"],
    )
    assert [(row["role"], row["turn_id"]) for row in tail_prev["messages"]] == [("user", t1_id), ("agent", t1_id)]

    stale_cursor = page_chat_messages(
        sid,
        [_row("u1", "user", t1_id, "First question"), _row("u2", "user", t2_id, "Second question"), _row("a1", "agent", t1_id, "First reply")],
        limit=2,
    )["message_page"]["next_cursor"]
    with pytest.raises(ValueError, match="history cursor source changed"):
        project_chat_session_snapshot(tmp_path / "runtime", store, sid, registry=tmp_path / "registry.json", message_limit=2, message_cursor=stale_cursor)


def test_claim_accepts_already_published_display_message_turn(tmp_path: Path) -> None:
    store, sid = _make_store_and_session(tmp_path)
    accepted = store.accept_managed_turn(
        sid,
        client_turn_id="managed-display",
        message="Internal execution prompt.",
        display_message="Visible user summary.",
        origin="native_loopx",
    ).turn
    tid = str(accepted["turn_id"])
    store.update_session(sid, status="ready", active_turn_id=None)
    claimed = store.claim_next_queued_turn(sid)
    assert claimed is not None and claimed["turn_id"] == tid
    rows = [row for row in _read_journal(store, sid) if row.get("turn_id") == tid]
    assert len(rows) == 1 and rows[0]["text"] == "Visible user summary."


def test_large_image_queued_turn_exceeds_inline_ipc_cap_on_preview_claim_and_retry(
    tmp_path: Path,
) -> None:
    import base64

    store, sid = _make_store_and_session(tmp_path)
    # 6.8 MB raw -> ~9.1 MB base64 (> 8 MiB inline effect_runtime IPC limit).
    raw_size = 6_800_000
    data_url = "data:image/png;base64," + base64.b64encode(b"\x89" * raw_size).decode("ascii")
    assert len(data_url) > 8 * 1024 * 1024
    # Store directly on the queued turn record to keep this test focused on
    # the queued-preview/claim/replay IPC paths (within CHAT_IMAGE_MAX_TOTAL_BYTES).
    queued, _ = store.create_queued_turn(
        sid,
        client_turn_id="large-img",
        message="Large image follow-up",
        origin="web",
    )
    qid = str(queued["turn_id"])
    attachment = {
        "id": "large-1",
        "name": "large.png",
        "mime_type": "image/png",
        "size": raw_size,
        "data_url": data_url,
    }
    turn_path = store._turn_path(sid, qid)
    raw_turn = json.loads(turn_path.read_text(encoding="utf-8"))
    raw_turn["attachments"] = [attachment]
    turn_path.write_text(json.dumps(raw_turn), encoding="utf-8")

    # 1) Pending single-turn preview succeeds without hitting request_too_large.
    preview = project_chat_session_snapshot(
        tmp_path / "runtime",
        store,
        sid,
        registry=tmp_path / "registry.json",
        message_limit=200,
        turn_id=qid,
    )
    assert len(preview["messages"]) == 1
    assert preview["messages"][0]["attachments"][0]["id"] == "large-1"
    assert len(preview["messages"][0]["attachments"][0]["data_url"]) == len(data_url)

    # 2) Dequeue succeeds, and a crash-retry right after append_message replays cleanly.
    # Simulate a crash after the queued user row landed in messages.jsonl while the
    # Turn record is still queued; claim_next_queued_turn runs inside TypeScript and
    # must replay without hitting request_too_large or duplicating the row.
    store.append_message(
        sid,
        message_id=f"queue.{qid}",
        role="user",
        turn_id=qid,
        text="Large image follow-up",
        origin="web",
        attachments=[attachment],
    )
    reopened = ChatSessionStore(tmp_path / "runtime", startup_maintenance=False)
    claimed = reopened.claim_next_queued_turn(sid, host_claim_id="large-host")
    assert claimed is not None and claimed["turn_id"] == qid
    journal = _read_journal(reopened, sid)
    assert len(journal) == 1
    assert journal[0]["message_id"] == f"queue.{qid}"
    assert len(journal[0]["attachments"][0]["data_url"]) == len(data_url)


def test_order_legacy_queued_messages_rejects_duplicate_indices(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.control_plane import effect_runtime

    monkeypatch.setattr(
        effect_runtime,
        "effect_runtime_projection_result",
        lambda *_a, **_kw: {"changed": True, "order": [0, 0]},
    )
    with pytest.raises(ValueError, match="invalid order"):
        order_legacy_queued_messages(
            [_row("u1", "user", "t1", "q1"), _row("u2", "user", "t2", "q2"), _row("a1", "agent", "t1", "r1")]
        )


def test_ordered_history_skips_rpc_and_preserves_journal_sha256(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.control_plane import effect_runtime

    calls: list[str] = []
    real_rpc = effect_runtime.effect_runtime_projection_result

    def spy(method: str, payload: dict[str, object]) -> object:
        calls.append(method)
        return real_rpc(method, payload)

    monkeypatch.setattr(effect_runtime, "effect_runtime_projection_result", spy)

    ordered = CachedJournalRows(
        [
            _row("u1", "user", "t1", "q1"),
            _row("s1", "user", "t1", "steer1"),
            _row("a1", "agent", "t1", "r1"),
            _row("u2", "user", "t2", "q2"),
            _row("a2", "agent", "t2", "r2"),
            {**_row("f1", "agent", "t1", "followup"), "origin": "manager_followup"},
            _row("settled.t1", "agent", "t1", "settled"),
        ],
        journal_sha256=b"ordered-digest",
    )
    result = order_legacy_queued_messages(ordered)
    assert result is ordered
    assert getattr(result, "journal_sha256", None) == b"ordered-digest"
    assert calls == []

    interleaved = CachedJournalRows(
        [
            _row("u1", "user", "t1", "q1"),
            _row("u2", "user", "t2", "q2"),
            _row("a1", "agent", "t1", "r1"),
            _row("a2", "agent", "t2", "r2"),
        ],
        journal_sha256=b"interleaved-digest",
    )
    reordered = order_legacy_queued_messages(interleaved)
    assert calls == ["chat.history.order_legacy_queued"]
    assert [row["message_id"] for row in reordered] == ["u1", "a1", "u2", "a2"]


def test_ts_queued_action_handlers_match_ts_exported_constants() -> None:
    import re
    import subprocess

    repo_root = Path(__file__).resolve().parents[1]
    ts_path = repo_root / "loopx" / "control_plane" / "turn_driver" / "chat_queue_steering.ts"
    completed = subprocess.run(
        [
            "node",
            "--experimental-strip-types",
            "-e",
            (
                f"import {{QUEUED_CHAT_CLAIM_ACTIONS, QUEUED_CHAT_INPUT_RECOVERY_ACTIONS}} "
                f"from {json.dumps(ts_path.as_uri())}; "
                "console.log(JSON.stringify({claim: QUEUED_CHAT_CLAIM_ACTIONS, "
                "recovery: QUEUED_CHAT_INPUT_RECOVERY_ACTIONS}));"
            ),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    ts_actions = json.loads(completed.stdout)

    def _handled_switch_cases(ts_file: Path, fn_name: str, switch_expr: str) -> set[str]:
        source = ts_file.read_text(encoding="utf-8")
        fn_start = source.index(f"export async function {fn_name}(")
        switch_marker = f"switch ({switch_expr}) {{"
        switch_start = source.index(switch_marker, fn_start) + len(switch_marker)
        depth = 1
        idx = switch_start
        while idx < len(source) and depth > 0:
            if source[idx] == "{":
                depth += 1
            elif source[idx] == "}":
                depth -= 1
            idx += 1
        block = source[switch_start : idx - 1]
        return set(re.findall(r'\bcase\s+"([^"]+)":', block))

    claim_handled = _handled_switch_cases(
        repo_root / "loopx" / "control_plane" / "chat" / "chat_managed_turn_store.ts",
        "claimNextQueuedTurn",
        "claimPlan.action",
    )
    recovery_handled = _handled_switch_cases(
        repo_root / "loopx" / "control_plane" / "chat" / "chat_ingress_queue_store.ts",
        "recoverQueuedTurnInputUnlocked",
        "plan.action",
    )
    assert claim_handled == set(ts_actions["claim"])
    assert recovery_handled == set(ts_actions["recovery"])


def test_admission_validator_recovers_orphaned_mutations_in_fifo_order(tmp_path: Path) -> None:
    store, sid = _make_store_and_session(tmp_path)
    t1, _ = store.create_queued_turn(sid, client_turn_id="val-edit-1", message="Old head", origin="web")
    t1_id = str(t1["turn_id"])
    t2, _ = store.create_queued_turn(sid, client_turn_id="val-next-2", message="Second item", origin="web")
    t2_id = str(t2["turn_id"])

    t1_path = store._turn_path(sid, t1_id)
    raw_t1 = json.loads(t1_path.read_text(encoding="utf-8"))
    raw_t1["_queue_mutation"] = {
        "operation_id": "val-edit-op",
        "action": "edit",
        "expected_revision": 0,
        "input_revision": 1,
        "message": "Edited head",
    }
    t1_path.write_text(json.dumps(raw_t1), encoding="utf-8")

    observed: list[tuple[str, str, int | None]] = []

    def validator(turn: dict[str, object]) -> None:
        observed.append((str(turn["turn_id"]), str(turn.get("message")), turn.get("input_revision")))  # type: ignore[arg-type]

    claimed = store.claim_next_queued_turn(sid, host_claim_id="host-val-1", admission_validator=validator)
    assert claimed is not None and claimed["turn_id"] == t1_id
    assert claimed["message"] == "Edited head"
    assert observed == [(t1_id, "Edited head", 1)]

    store.release_active_turn(sid, t1_id)
    store.update_turn(sid, t1_id, status="completed")

    # Orphaned cancel on t2 followed by t3 advances cleanly to t3.
    t3, _ = store.create_queued_turn(sid, client_turn_id="val-after-cancel-3", message="Third item", origin="web")
    t3_id = str(t3["turn_id"])
    t2_path = store._turn_path(sid, t2_id)
    raw_t2 = json.loads(t2_path.read_text(encoding="utf-8"))
    raw_t2["_queue_mutation"] = {
        "operation_id": "val-cancel-op",
        "action": "cancel",
        "expected_revision": 0,
        "input_revision": 1,
    }
    t2_path.write_text(json.dumps(raw_t2), encoding="utf-8")

    observed.clear()
    claimed_t3 = store.claim_next_queued_turn(sid, host_claim_id="host-val-2", admission_validator=validator)
    assert claimed_t3 is not None and claimed_t3["turn_id"] == t3_id
    assert observed == [(t3_id, "Third item", None)]
    assert store.load_turn(sid, t2_id)["status"] == "interrupted"  # type: ignore[index]


def test_corrupt_queue_mutation_receipts_quarantine_and_advance(tmp_path: Path) -> None:
    store, sid = _make_store_and_session(tmp_path)
    cases = [
        ("empty", {}, "queued_turn_mutation_invalid", True),
        ("bad-op", {"operation_id": "bad/id", "action": "cancel", "expected_revision": 0, "input_revision": 1}, "queued_turn_mutation_invalid", True),
        ("blank-edit", {"operation_id": "blank-op", "action": "edit", "expected_revision": 0, "input_revision": 1, "message": "   "}, "queued_turn_mutation_invalid", True),
        ("stale-rev", {"operation_id": "stale-op", "action": "cancel", "expected_revision": 3, "input_revision": 4}, "queue_input_revision_conflict", False),
    ]
    for label, bad_mutation, expected_code, strict_rejects in cases:
        bad, _ = store.create_queued_turn(sid, client_turn_id=f"py-bad-{label}", message=f"Bad {label}", origin="web")
        bad_id = str(bad["turn_id"])
        healthy, _ = store.create_queued_turn(sid, client_turn_id=f"py-ok-{label}", message=f"OK {label}", origin="web")
        healthy_id = str(healthy["turn_id"])
        bad_path = store._turn_path(sid, bad_id)
        raw_bad = json.loads(bad_path.read_text(encoding="utf-8"))
        raw_bad["_queue_mutation"] = bad_mutation
        bad_path.write_text(json.dumps(raw_bad), encoding="utf-8")

        # Strict GET /queue read still fails closed on structurally corrupt metadata.
        if strict_rejects:
            with pytest.raises((ValueError, RuntimeError)):
                store.queued_turns(sid, strict=True, include_reserved=True)
        # Recovery check wakes consumer even when the head carries a corrupt/stale mutation.
        assert store.has_queued_claim_work(sid) is True

        claimed = store.claim_next_queued_turn(sid, host_claim_id=f"host-py-{label}")
        assert claimed is not None and claimed["turn_id"] == healthy_id
        quarantined = store.load_turn(sid, bad_id)
        assert quarantined is not None
        assert quarantined["status"] == "failed"
        assert quarantined["error_code"] == expected_code
        assert "_queue_mutation" not in quarantined
        events = store.events_after(sid, bad_id, None)
        assert any(ev.get("kind") == "turn.failed" and ev.get("payload", {}).get("error_code") == expected_code for ev in events)
        store.release_active_turn(sid, healthy_id)
        store.update_turn(sid, healthy_id, status="completed")


def test_cold_start_and_consumer_wake_for_sole_mutation_turn(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from types import SimpleNamespace
    from loopx.hosts import chat_generation

    store, sid = _make_store_and_session(tmp_path)
    sole, _ = store.create_queued_turn(sid, client_turn_id="sole-mut", message="Sole item", origin="web")
    sole_id = str(sole["turn_id"])
    sole_path = store._turn_path(sid, sole_id)
    raw = json.loads(sole_path.read_text(encoding="utf-8"))
    raw["_queue_mutation"] = {
        "operation_id": "sole-cancel-op",
        "action": "cancel",
        "expected_revision": 0,
        "input_revision": 1,
    }
    sole_path.write_text(json.dumps(raw), encoding="utf-8")

    # Default queued_turns hides _queue_mutation, while has_queued_claim_work wakes recovery.
    assert store.queued_turns(sid) == []
    assert store.has_queued_claim_work(sid) is True

    resumed: list[str] = []
    monkeypatch.setattr(
        "loopx.chat.session_open.session_context",
        lambda *_a, **_kw: {"project": str(tmp_path), "objective": "obj", "title": "title"},
    )
    fake_server = SimpleNamespace(
        chat_store=store,
        registry_path=tmp_path / "registry.json",
        runtime_controller=SimpleNamespace(
            recover_exited_turn=lambda *_a, **_kw: None,
            resume_session_queue=lambda *, session_id, **_kw: resumed.append(session_id),
        ),
    )
    chat_generation._resume(fake_server, sid)  # type: ignore[arg-type]
    assert resumed == [sid]

    # Pending steering without _queue_mutation must NOT wake recovery.
    raw.pop("_queue_mutation")
    raw["_queue_steering"] = {
        "schema_version": "loopx_chat_queue_steering_v1",
        "status": "pending",
        "client_ingress_id": "ing-only",
        "target_turn_id": "active-only",
        "operation_id": "op-only",
    }
    sole_path.write_text(json.dumps(raw), encoding="utf-8")
    assert store.has_queued_claim_work(sid) is False
