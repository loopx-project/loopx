from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import threading
import time

import pytest

from loopx.capabilities.native_chat.session_archive import (
    CHAT_SESSION_ARCHIVE_MANIFEST_SCHEMA_VERSION,
)
from loopx.chat.store import CHAT_TURN_SCHEMA_VERSION, ChatSessionStore


def _make_store(tmp_path: Path) -> ChatSessionStore:
    return ChatSessionStore(tmp_path / "runtime", startup_maintenance=False)


def _create_steward_session(store: ChatSessionStore) -> dict[str, object]:
    session = store.create_session(
        goal_id="steward-test-goal",
        agent_id="codex",
        adapter_kind="codex",
        upstream_thread_id="thread-archive-test-001",
        channel_id="manager.archive-test",
    )
    session_path = store._session_path(str(session["session_id"]))
    payload = json.loads(session_path.read_text(encoding="utf-8"))
    payload["steward_context"] = {"binding_id": "binding-test-001"}
    payload["native_working_checkpoint"] = {
        "thread_id": "thread-archive-test-001",
        "turn_id": "turn-0001",
    }
    payload["answer_review"] = False
    session_path.write_text(json.dumps(payload), encoding="utf-8")
    return payload


def _seed_terminal_turn(
    store: ChatSessionStore,
    session_id: str,
    turn_id: str,
    *,
    status: str = "completed",
    completed_at: str,
    with_events: bool = True,
    with_stale_locks: bool = True,
) -> None:
    turns_dir = store._session_dir(session_id) / "turns"
    turns_dir.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": CHAT_TURN_SCHEMA_VERSION,
        "session_id": session_id,
        "turn_id": turn_id,
        "client_turn_id": f"client-{turn_id}",
        "status": status,
        "created_at": completed_at,
        "completed_at": completed_at,
        "last_activity_at": completed_at,
    }
    (turns_dir / f"{turn_id}.json").write_text(json.dumps(payload), encoding="utf-8")
    if with_events:
        (turns_dir / f"{turn_id}.events.jsonl").write_text(
            json.dumps({"event_id": f"ev-{turn_id}", "kind": "turn.completed"}) + "\n",
            encoding="utf-8",
        )
    if with_stale_locks:
        for suffix in (".json.lock", ".events.jsonl.lock", ".execution.lock"):
            (turns_dir / f"{turn_id}{suffix}").write_text("stale", encoding="utf-8")


@pytest.mark.parametrize("blocking_mode", ["active_turn_id", "running_turn", "queued_turn", "starting_turn"])
def test_archive_refuses_when_active_or_queued_turns_exist(tmp_path: Path, blocking_mode: str) -> None:
    store = _make_store(tmp_path)
    session = _create_steward_session(store)
    session_id = str(session["session_id"])

    for idx in range(6):
        turn_id = f"turn-{idx:04d}"
        _seed_terminal_turn(store, session_id, turn_id, completed_at=f"2026-12-01T00:0{idx}:00Z")
        store.append_message(session_id, role="user", text=f"msg {idx}", turn_id=turn_id)

    messages_path = store._session_dir(session_id) / "messages.jsonl"
    before_bytes = messages_path.read_bytes()
    turns_before = sorted(p.name for p in (store._session_dir(session_id) / "turns").iterdir())

    if blocking_mode == "active_turn_id":
        session_path = store._session_path(session_id)
        data = json.loads(session_path.read_text(encoding="utf-8"))
        data["active_turn_id"] = "turn-0005"
        session_path.write_text(json.dumps(data), encoding="utf-8")
    else:
        status = blocking_mode.removesuffix("_turn")
        _seed_terminal_turn(
            store,
            session_id,
            "turn-blocking",
            status=status,
            completed_at="2026-12-01T00:10:00Z",
            with_events=False,
            with_stale_locks=False,
        )
        turns_before = sorted(p.name for p in (store._session_dir(session_id) / "turns").iterdir())

    with pytest.raises(ValueError, match="active_turn_id|non-terminal"):
        store.archive_session_history(session_id, retain_messages=2, retain_turns=2)

    assert messages_path.read_bytes() == before_bytes
    assert sorted(p.name for p in (store._session_dir(session_id) / "turns").iterdir()) == turns_before
    assert not (store._session_dir(session_id) / "archives").exists()


def test_archive_is_lossless_and_preserves_referenced_turns_and_session_identity(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    session = _create_steward_session(store)
    session_id = str(session["session_id"])

    # Seed 10 old-to-new turns; turn-0001 is referenced by native_working_checkpoint,
    # and turn-0002 is referenced by a retained message even though both are older than retain_turns=3.
    for idx in range(1, 11):
        turn_id = f"turn-{idx:04d}"
        _seed_terminal_turn(
            store,
            session_id,
            turn_id,
            status="completed" if idx % 2 else "failed",
            completed_at=f"2026-12-01T00:{idx:02d}:00Z",
        )

    for idx in range(1, 9):
        store.append_message(session_id, role="user", text=f"old message {idx}", turn_id=f"turn-{idx:04d}")
    store.append_message(session_id, role="agent", text="recent reply referencing turn-0002", turn_id="turn-0002")
    store.append_message(session_id, role="agent", text="latest reply", turn_id="turn-0010")

    session_dir = store._session_dir(session_id)
    session_file_before = (session_dir / "session.json").read_bytes()
    messages_path = session_dir / "messages.jsonl"
    original_bytes = messages_path.read_bytes()
    original_messages = store.messages(session_id, strict=True)
    assert len(original_messages) == 10

    result = store.archive_session_history(
        session_id,
        retain_messages=3,
        retain_turns=3,
        archive_id="archive-test-run-1",
    )

    assert result["ok"] is True
    assert result["archived"] is True
    assert result["before_message_count"] == 10
    assert result["archived_message_count"] == 7
    assert result["after_message_count"] == 3
    assert result["before_turn_count"] == 10
    # Retained turns: newest 3 (turn-0008, turn-0009, turn-0010) + turn-0001 (checkpoint) + turn-0002 (retained message)
    assert result["after_turn_count"] == 5
    assert result["archived_turn_count"] == 5

    # session.json must remain byte-for-byte identical.
    assert (session_dir / "session.json").read_bytes() == session_file_before

    # Byte-exact lossless concatenation check.
    archived_path = Path(str(result["messages_archived_path"]))
    archived_bytes = archived_path.read_bytes()
    retained_bytes = messages_path.read_bytes()
    assert archived_bytes + retained_bytes == original_bytes
    assert hashlib.sha256(archived_bytes).hexdigest() == result["messages_archived_sha256"]

    # Manifest verification.
    manifest = json.loads(Path(str(result["manifest_path"])).read_text(encoding="utf-8"))
    assert manifest["schema_version"] == CHAT_SESSION_ARCHIVE_MANIFEST_SCHEMA_VERSION
    assert manifest["session_id"] == session_id
    assert manifest["messages_archived_sha256"] == hashlib.sha256(archived_bytes).hexdigest()
    assert manifest["retained_message_count"] == 3
    assert manifest["retained_turn_count"] == 5
    assert manifest["before_message_bytes"] == len(original_bytes)
    assert manifest["archived_message_bytes"] + manifest["retained_message_bytes"] == len(original_bytes)
    assert "rollback" in manifest

    # Verify turns/ retention & archived turn bundle layout.
    turns_dir = session_dir / "turns"
    archive_turns_dir = Path(str(result["archive_dir"])) / "turns"
    retained_turn_jsons = sorted(p.stem for p in turns_dir.glob("*.json"))
    archived_turn_jsons = sorted(p.stem for p in archive_turns_dir.glob("*.json"))
    assert retained_turn_jsons == ["turn-0001", "turn-0002", "turn-0008", "turn-0009", "turn-0010"]
    assert archived_turn_jsons == ["turn-0003", "turn-0004", "turn-0005", "turn-0006", "turn-0007"]
    for archived_id in archived_turn_jsons:
        assert (archive_turns_dir / f"{archived_id}.events.jsonl").exists()
        for suffix in (".json.lock", ".events.jsonl.lock", ".execution.lock"):
            assert not (turns_dir / f"{archived_id}{suffix}").exists()
    # Retained turn lock files remain untouched.
    assert (turns_dir / "turn-0010.json.lock").exists()

    # Readback through ChatSessionStore only sees retained messages and ignores archives/.
    snapshot = store.session_snapshot(session_id, strict_messages=True)
    assert [m["message_id"] for m in snapshot["messages"]] == [m["message_id"] for m in original_messages[-3:]]
    assert store.queued_turns(session_id) == []
    turn, created = store.create_turn(session_id, client_turn_id="post-archive-client", message="hello")
    assert created is True
    assert turn["status"] == "queued"


def test_archive_noop_when_within_retention_limits(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    session = _create_steward_session(store)
    session_id = str(session["session_id"])

    _seed_terminal_turn(store, session_id, "turn-0001", completed_at="2026-12-01T00:01:00Z")
    store.append_message(session_id, role="user", text="only message", turn_id="turn-0001")

    res = store.archive_session_history(session_id, retain_messages=10, retain_turns=10)
    assert res["ok"] is True
    assert res["archived"] is False
    assert res["reason"] == "within_retention_limits"
    assert not (store._session_dir(session_id) / "archives").exists()


def test_archive_scales_readback_latency_after_rotation(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    session = _create_steward_session(store)
    session_id = str(session["session_id"])

    payload_text = "x" * 2048
    for idx in range(400):
        turn_id = f"turn-{idx:04d}"
        _seed_terminal_turn(
            store,
            session_id,
            turn_id,
            completed_at=f"2026-12-01T{idx // 60:02d}:{idx % 60:02d}:00Z",
            with_events=False,
        )
        store.append_message(session_id, role="agent", text=f"{idx}:{payload_text}", turn_id=turn_id)

    t0 = time.perf_counter()
    res = store.archive_session_history(session_id, retain_messages=20, retain_turns=10)
    assert res["archived"] is True
    assert res["after_message_count"] == 20
    # 20 retained messages reference distinct turns plus turn-0001 from native_working_checkpoint.
    assert res["after_turn_count"] == 21

    t1 = time.perf_counter()
    snap = store.session_snapshot(session_id, strict_messages=True)
    read_ms = (time.perf_counter() - t1) * 1000
    assert len(snap["messages"]) == 20
    assert read_ms < 500.0
    assert (t1 - t0) < 15.0


def test_archive_preserves_parked_and_rejects_invalid_limits(tmp_path: Path) -> None:
    store = _make_store(tmp_path)
    session = _create_steward_session(store)
    session_id = str(session["session_id"])

    session_path = store._session_path(session_id)
    payload = json.loads(session_path.read_text(encoding="utf-8"))
    payload["parked_native_working"] = {"turn_id": "turn-0002"}
    session_path.write_text(json.dumps(payload), encoding="utf-8")

    for idx in range(1, 6):
        turn_id = f"turn-{idx:04d}"
        _seed_terminal_turn(
            store,
            session_id,
            turn_id,
            completed_at=f"2026-12-01T00:0{idx}:00Z",
            with_events=False,
            with_stale_locks=False,
        )
        store.append_message(session_id, role="user", text=f"m{idx}", turn_id=turn_id)

    with pytest.raises(ValueError, match="retain_messages"):
        store.archive_session_history(session_id, retain_messages=-1)
    with pytest.raises(ValueError, match="retain_turns"):
        store.archive_session_history(session_id, retain_turns=True)

    res = store.archive_session_history(session_id, retain_messages=1, retain_turns=1)
    assert res["archived"] is True
    retained_turns = sorted(p.stem for p in (store._session_dir(session_id) / "turns").glob("*.json"))
    assert retained_turns == ["turn-0001", "turn-0002", "turn-0005"]


def test_archive_manifest_write_failure_preserves_live_turns_and_allows_same_id_retry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from loopx.capabilities.native_chat import session_archive as session_archive_mod

    store = _make_store(tmp_path)
    session = _create_steward_session(store)
    session_id = str(session["session_id"])

    for idx in range(1, 5):
        turn_id = f"turn-{idx:04d}"
        _seed_terminal_turn(
            store,
            session_id,
            turn_id,
            completed_at=f"2026-12-01T00:0{idx}:00Z",
            with_events=True,
            with_stale_locks=True,
        )
        store.append_message(session_id, role="user", text=f"m{idx}", turn_id=turn_id)

    real_write_json_atomic = session_archive_mod.write_json_atomic
    failed_once = {"done": False}

    def _fail_manifest_once(path: Path, payload: object, **kwargs: object) -> None:
        if path.name == "manifest.json" and not failed_once["done"]:
            failed_once["done"] = True
            raise OSError("simulated disk full during manifest write")
        real_write_json_atomic(path, payload, **kwargs)

    monkeypatch.setattr(session_archive_mod, "write_json_atomic", _fail_manifest_once)

    with pytest.raises(OSError, match="simulated disk full"):
        store.archive_session_history(
            session_id,
            retain_messages=1,
            retain_turns=1,
            archive_id="archive-retry-01",
        )

    # Live turns, events, messages, and archives directory must remain intact on manifest failure.
    assert store.load_turn(session_id, "turn-0002") is not None
    assert (store._session_dir(session_id) / "turns" / "turn-0002.events.jsonl").exists()
    assert len(store.session_snapshot(session_id, strict_messages=True)["messages"]) == 4
    archives_root = store._session_dir(session_id) / "archives"
    assert not (archives_root / "archive-retry-01").exists()
    assert list(archives_root.iterdir()) == []

    # Retrying with the exact same archive_id succeeds cleanly.
    res = store.archive_session_history(
        session_id,
        retain_messages=1,
        retain_turns=1,
        archive_id="archive-retry-01",
    )
    assert res["archived"] is True
    assert res["archive_id"] == "archive-retry-01"
    manifest = json.loads((archives_root / "archive-retry-01" / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["messages_archived_sha256"] == res["messages_archived_sha256"]
    assert store.load_turn(session_id, "turn-0002") is None
    assert store.load_turn(session_id, "turn-0004") is not None
    assert len(store.session_snapshot(session_id, strict_messages=True)["messages"]) == 1


def test_archive_synchronizes_buffered_and_concurrent_append_events(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import loopx.capabilities.native_chat.session_archive as session_archive_mod

    store = _make_store(tmp_path)
    concurrent_store = _make_store(tmp_path)
    session = _create_steward_session(store)
    session_id = str(session["session_id"])

    for idx in (2, 3):
        turn_id = f"turn-{idx:04d}"
        _seed_terminal_turn(
            store,
            session_id,
            turn_id,
            completed_at=f"2026-12-01T00:0{idx}:00Z",
            with_events=False,
            with_stale_locks=False,
        )
        store.append_message(session_id, role="user", text=f"m{idx}", turn_id=turn_id)

    buffered_event = store.append_event(
        session_id,
        "turn-0002",
        kind="agent.note",
        payload={"seq": 1},
        buffered=True,
    )

    real_write_bytes_atomic = session_archive_mod.write_bytes_atomic
    writer_results: list[dict[str, object]] = []
    writer_errors: list[BaseException] = []
    writer_started = threading.Event()
    writer_thread: threading.Thread | None = None

    def _run_concurrent_append() -> None:
        writer_started.set()
        try:
            writer_results.append(
                concurrent_store.append_event(
                    session_id,
                    "turn-0002",
                    kind="agent.note",
                    payload={"seq": 2},
                )
            )
        except BaseException as exc:  # pragma: no cover - asserted empty below
            writer_errors.append(exc)

    def _spawn_concurrent_writer_before_unlink(path: Path, content: bytes, **kwargs: object) -> None:
        nonlocal writer_thread
        if path.name == "messages.jsonl" and writer_thread is None:
            writer_thread = threading.Thread(target=_run_concurrent_append, daemon=True)
            writer_thread.start()
            assert writer_started.wait(timeout=2.0)
            # Give the second store enough time to contend on the turn event lock while archive still holds it.
            time.sleep(0.05)
        real_write_bytes_atomic(path, content, **kwargs)

    monkeypatch.setattr(session_archive_mod, "write_bytes_atomic", _spawn_concurrent_writer_before_unlink)

    res = store.archive_session_history(
        session_id,
        retain_messages=1,
        retain_turns=1,
        archive_id="archive-sync-events-01",
    )
    assert writer_thread is not None
    writer_thread.join(timeout=5.0)
    assert not writer_thread.is_alive()
    assert writer_errors == []
    assert len(writer_results) == 1
    concurrent_event = writer_results[0]

    archived_events_path = (
        store._session_dir(session_id)
        / "archives"
        / str(res["archive_id"])
        / "turns"
        / "turn-0002.events.jsonl"
    )
    live_events_path = store._session_dir(session_id) / "turns" / "turn-0002.events.jsonl"

    archived_rows = [
        json.loads(line)
        for line in archived_events_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    live_rows = (
        [
            json.loads(line)
            for line in live_events_path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        if live_events_path.exists()
        else []
    )

    assert any(row["event_id"] == buffered_event["event_id"] for row in archived_rows)
    all_event_ids = [str(row["event_id"]) for row in [*archived_rows, *live_rows]]
    assert len(all_event_ids) == 2
    assert set(all_event_ids) == {
        str(buffered_event["event_id"]),
        str(concurrent_event["event_id"]),
    }


def test_archive_resumes_after_messages_replace_failure_without_duplicating(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import loopx.capabilities.native_chat.session_archive as session_archive_mod

    store = _make_store(tmp_path)
    session = _create_steward_session(store)
    session_id = str(session["session_id"])

    for idx in (2, 3, 4):
        turn_id = f"turn-{idx:04d}"
        _seed_terminal_turn(
            store,
            session_id,
            turn_id,
            completed_at=f"2026-12-01T00:0{idx}:00Z",
            with_events=True,
            with_stale_locks=True,
        )
        store.append_message(session_id, role="user", text=f"m{idx}", turn_id=turn_id)

    real_write_bytes_atomic = session_archive_mod.write_bytes_atomic
    failed_once = {"done": False}

    def _fail_messages_replace_once(path: Path, content: bytes, **kwargs: object) -> None:
        if path.name == "messages.jsonl" and not failed_once["done"]:
            failed_once["done"] = True
            raise OSError("simulated failure replacing messages.jsonl")
        real_write_bytes_atomic(path, content, **kwargs)

    monkeypatch.setattr(session_archive_mod, "write_bytes_atomic", _fail_messages_replace_once)

    with pytest.raises(OSError, match="simulated failure replacing messages.jsonl"):
        store.archive_session_history(
            session_id,
            retain_messages=1,
            retain_turns=1,
            archive_id="archive-resume-01",
        )

    archives_root = store._session_dir(session_id) / "archives"
    archive_dir = archives_root / "archive-resume-01"
    assert archive_dir.is_dir()
    mid_manifest = json.loads((archive_dir / "manifest.json").read_text(encoding="utf-8"))
    assert mid_manifest["commit_phase"] == "archive_published"
    assert mid_manifest["archived_turn_ids"] == ["turn-0002", "turn-0003"]
    assert len(store.session_snapshot(session_id, strict_messages=True)["messages"]) == 3
    assert store.load_turn(session_id, "turn-0002") is not None

    monkeypatch.undo()
    res = store.archive_session_history(
        session_id,
        retain_messages=1,
        retain_turns=1,
        archive_id="archive-resume-01",
    )
    assert res["archived"] is True
    assert res["archive_id"] == "archive-resume-01"
    assert res["archived_message_count"] == 2
    assert res["after_message_count"] == 1

    final_manifest = json.loads((archive_dir / "manifest.json").read_text(encoding="utf-8"))
    assert final_manifest["commit_phase"] == "committed"

    archived_messages = [
        json.loads(line)["text"]
        for line in (archive_dir / "messages.archived.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    live_messages = [
        str(msg["text"])
        for msg in store.session_snapshot(session_id, strict_messages=True)["messages"]
    ]
    assert archived_messages == ["m2", "m3"]
    assert live_messages == ["m4"]
    assert store.load_turn(session_id, "turn-0002") is None
    assert store.load_turn(session_id, "turn-0003") is None
    assert store.load_turn(session_id, "turn-0004") is not None

    with pytest.raises(FileExistsError, match="archive directory already exists"):
        store.archive_session_history(
            session_id,
            retain_messages=1,
            retain_turns=1,
            archive_id="archive-resume-01",
        )


def test_archive_resume_preserves_events_appended_during_interruption(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import loopx.capabilities.native_chat.session_archive as session_archive_mod

    store = _make_store(tmp_path)
    second_store = _make_store(tmp_path)
    session = _create_steward_session(store)
    session_id = str(session["session_id"])

    for idx in (2, 3):
        turn_id = f"turn-{idx:04d}"
        _seed_terminal_turn(
            store,
            session_id,
            turn_id,
            completed_at=f"2026-12-01T00:0{idx}:00Z",
            with_events=False,
            with_stale_locks=False,
        )
        store.append_message(session_id, role="user", text=f"m{idx}", turn_id=turn_id)

    ev1 = store.append_event(
        session_id,
        "turn-0002",
        kind="agent.note",
        payload={"seq": 1},
    )

    real_write_bytes_atomic = session_archive_mod.write_bytes_atomic
    failed_once = {"done": False}

    def _fail_messages_replace_once(path: Path, content: bytes, **kwargs: object) -> None:
        if path.name == "messages.jsonl" and not failed_once["done"]:
            failed_once["done"] = True
            raise OSError("simulated failure replacing messages.jsonl")
        real_write_bytes_atomic(path, content, **kwargs)

    monkeypatch.setattr(session_archive_mod, "write_bytes_atomic", _fail_messages_replace_once)

    with pytest.raises(OSError, match="simulated failure replacing messages.jsonl"):
        store.archive_session_history(
            session_id,
            retain_messages=1,
            retain_turns=1,
            archive_id="archive-resume-events-01",
        )

    # During the interruption, a second store appends event 2 to turn-0002.
    ev2 = second_store.append_event(
        session_id,
        "turn-0002",
        kind="agent.note",
        payload={"seq": 2},
    )
    live_events_before_retry = [
        row["event_id"] for row in store.events_after(session_id, "turn-0002", None)
    ]
    assert live_events_before_retry == [ev1["event_id"], ev2["event_id"]]

    monkeypatch.undo()
    res = store.archive_session_history(
        session_id,
        retain_messages=1,
        retain_turns=1,
        archive_id="archive-resume-events-01",
    )
    assert res["archived"] is True
    assert res["commit_phase"] == "committed"

    live_events_path = store._session_dir(session_id) / "turns" / "turn-0002.events.jsonl"
    assert not live_events_path.exists()
    archived_events_path = (
        store._session_dir(session_id)
        / "archives"
        / "archive-resume-events-01"
        / "turns"
        / "turn-0002.events.jsonl"
    )
    archived_rows = [
        json.loads(line)
        for line in archived_events_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert [row["event_id"] for row in archived_rows] == [ev1["event_id"], ev2["event_id"]]
    assert [row["payload"] for row in archived_rows] == [{"seq": 1}, {"seq": 2}]


def test_archive_resume_fails_closed_when_live_events_diverge(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import loopx.capabilities.native_chat.session_archive as session_archive_mod

    store = _make_store(tmp_path)
    session = _create_steward_session(store)
    session_id = str(session["session_id"])

    for idx in (2, 3):
        turn_id = f"turn-{idx:04d}"
        _seed_terminal_turn(
            store,
            session_id,
            turn_id,
            completed_at=f"2026-12-01T00:0{idx}:00Z",
            with_events=True,
            with_stale_locks=False,
        )
        store.append_message(session_id, role="user", text=f"m{idx}", turn_id=turn_id)

    real_write_bytes_atomic = session_archive_mod.write_bytes_atomic
    failed_once = {"done": False}

    def _fail_messages_replace_once(path: Path, content: bytes, **kwargs: object) -> None:
        if path.name == "messages.jsonl" and not failed_once["done"]:
            failed_once["done"] = True
            raise OSError("simulated failure replacing messages.jsonl")
        real_write_bytes_atomic(path, content, **kwargs)

    monkeypatch.setattr(session_archive_mod, "write_bytes_atomic", _fail_messages_replace_once)

    with pytest.raises(OSError, match="simulated failure replacing messages.jsonl"):
        store.archive_session_history(
            session_id,
            retain_messages=1,
            retain_turns=1,
            archive_id="archive-resume-conflict-01",
        )

    monkeypatch.undo()
    live_events_path = store._session_dir(session_id) / "turns" / "turn-0002.events.jsonl"
    diverged_payload = json.dumps({"event_id": "rewritten", "kind": "agent.note"}) + "\n"
    live_events_path.write_text(diverged_payload, encoding="utf-8")

    with pytest.raises(ValueError, match="diverged from published archive"):
        store.archive_session_history(
            session_id,
            retain_messages=1,
            retain_turns=1,
            archive_id="archive-resume-conflict-01",
        )

    assert live_events_path.read_text(encoding="utf-8") == diverged_payload
    assert store.load_turn(session_id, "turn-0002") is not None


def test_archive_400_turns_under_256_fd_limit_and_resumes_with_concurrent_append(tmp_path: Path) -> None:
    if sys.platform == "win32":
        pytest.skip("RLIMIT_NOFILE applies to POSIX file descriptor limits")

    script = """
import json
import resource
import sys
from pathlib import Path

import loopx.capabilities.native_chat.session_archive as session_archive_mod
from loopx.chat.store import CHAT_TURN_SCHEMA_VERSION, ChatSessionStore

soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
target_soft = 256 if hard == resource.RLIM_INFINITY else min(256, hard)
resource.setrlimit(resource.RLIMIT_NOFILE, (target_soft, hard))

runtime_root = Path(sys.argv[1])
store = ChatSessionStore(runtime_root, startup_maintenance=False)
second_store = ChatSessionStore(runtime_root, startup_maintenance=False)

session = store.create_session(
    goal_id="steward-fd-test-goal",
    agent_id="codex",
    adapter_kind="codex",
    upstream_thread_id="thread-fd-test-001",
    channel_id="manager.fd-test",
)
session_id = str(session["session_id"])
turns_dir = store._session_dir(session_id) / "turns"
turns_dir.mkdir(parents=True, exist_ok=True)

for idx in range(2, 402):
    turn_id = f"turn-{idx:04d}"
    ts = f"2026-12-01T{idx // 60:02d}:{idx % 60:02d}:00Z"
    (turns_dir / f"{turn_id}.json").write_text(
        json.dumps(
            {
                "schema_version": CHAT_TURN_SCHEMA_VERSION,
                "session_id": session_id,
                "turn_id": turn_id,
                "client_turn_id": f"client-{turn_id}",
                "status": "completed",
                "created_at": ts,
                "completed_at": ts,
                "last_activity_at": ts,
            }
        ),
        encoding="utf-8",
    )
    (turns_dir / f"{turn_id}.events.jsonl").write_text(
        json.dumps({"event_id": f"ev-{turn_id}", "sequence": 1, "kind": "turn.completed"}) + "\\n",
        encoding="utf-8",
    )
    store.append_message(session_id, role="user", text=f"m{idx}", turn_id=turn_id)

real_write_bytes_atomic = session_archive_mod.write_bytes_atomic
failed_once = {"done": False}

def _fail_messages_replace_once(path, content, **kwargs):
    if path.name == "messages.jsonl" and not failed_once["done"]:
        failed_once["done"] = True
        raise OSError("simulated failure after staging 320 turns")
    real_write_bytes_atomic(path, content, **kwargs)

session_archive_mod.write_bytes_atomic = _fail_messages_replace_once
try:
    try:
        store.archive_session_history(
            session_id,
            retain_messages=80,
            retain_turns=80,
            archive_id="archive-fd-limit-01",
        )
        raise AssertionError("expected simulated messages.jsonl failure")
    except OSError:
        pass
finally:
    session_archive_mod.write_bytes_atomic = real_write_bytes_atomic

# Concurrent second-store append to an archived turn during the interruption window.
concurrent_ev = second_store.append_event(
    session_id,
    "turn-0002",
    kind="agent.note",
    payload={"seq": 2},
)

res = store.archive_session_history(
    session_id,
    retain_messages=80,
    retain_turns=80,
    archive_id="archive-fd-limit-01",
)
assert res["archived"] is True
assert res["commit_phase"] == "committed"
assert res["before_turn_count"] == 400
assert res["archived_turn_count"] == 320
assert res["after_turn_count"] == 80
assert res["after_message_count"] == 80

archived_events = [
    json.loads(line)
    for line in (
        store._session_dir(session_id)
        / "archives"
        / "archive-fd-limit-01"
        / "turns"
        / "turn-0002.events.jsonl"
    )
    .read_text(encoding="utf-8")
    .splitlines()
    if line.strip()
]
assert [row["event_id"] for row in archived_events] == ["ev-turn-0002", concurrent_ev["event_id"]]
assert not (turns_dir / "turn-0002.events.jsonl").exists()
assert len(list(turns_dir.glob("*.json"))) == 80
assert len(list(turns_dir.glob("*.lock"))) == 0
print("SUBPROCESS_FD_LIMIT_OK", res["archived_turn_count"], res["after_turn_count"])
"""

    completed = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path / "runtime")],
        check=True,
        capture_output=True,
        text=True,
    )
    assert "SUBPROCESS_FD_LIMIT_OK 320 80" in completed.stdout


def test_archive_serializes_concurrent_startup_compaction_from_second_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import loopx.capabilities.native_chat.session_archive as session_archive_mod

    store_a = _make_store(tmp_path)
    store_b = _make_store(tmp_path)
    session = _create_steward_session(store_a)
    session_id = str(session["session_id"])

    turns_dir = store_a._session_dir(session_id) / "turns"
    for idx in range(2, 8):
        turn_id = f"turn-{idx:04d}"
        _seed_terminal_turn(
            store_a,
            session_id,
            turn_id,
            completed_at=f"2026-12-01T00:0{idx}:00Z",
            with_events=False,
        )
        (turns_dir / f"{turn_id}.events.jsonl").write_text(
            "".join(
                [
                    json.dumps({"event_id": f"d-{turn_id}", "sequence": 1, "kind": "answer.delta", "payload": {"text": "hi"}})
                    + "\n",
                    json.dumps({"event_id": f"c-{turn_id}", "sequence": 2, "kind": "turn.completed", "payload": {}})
                    + "\n",
                ]
            ),
            encoding="utf-8",
        )
        store_a.append_message(session_id, role="user", text=f"msg {idx}", turn_id=turn_id)

    compaction_started = threading.Event()
    compaction_done = threading.Event()
    compaction_errors: list[BaseException] = []
    compacted_counts: list[int] = []
    real_commit = session_archive_mod._commit_archive_phase

    def _run_compaction() -> None:
        compaction_started.set()
        try:
            compacted_counts.append(store_b.compact_completed_events(older_than_hours=0.0))
        except BaseException as exc:  # pragma: no cover - surfaced by assertion below
            compaction_errors.append(exc)
        finally:
            compaction_done.set()

    def _commit_with_concurrent_compaction(*args, **kwargs):
        worker = threading.Thread(target=_run_compaction, daemon=True)
        worker.start()
        assert compaction_started.wait(2.0)
        # Second store must wait for .maintenance until archival finishes committing.
        time.sleep(0.08)
        assert not compaction_done.is_set()
        return real_commit(*args, **kwargs)

    monkeypatch.setattr(session_archive_mod, "_commit_archive_phase", _commit_with_concurrent_compaction)
    result = store_a.archive_session_history(
        session_id,
        retain_messages=2,
        retain_turns=2,
        archive_id="archive-compact-race-01",
    )
    assert compaction_done.wait(5.0)
    assert not compaction_errors
    assert compacted_counts == [2]  # Only the 2 retained turns remained to compact.
    assert result["commit_phase"] == "committed"
    assert result["archived_turn_count"] == 4

    archived_events = [
        json.loads(line)
        for line in (
            store_a._session_dir(session_id)
            / "archives"
            / "archive-compact-race-01"
            / "turns"
            / "turn-0002.events.jsonl"
        )
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip()
    ]
    assert [row["kind"] for row in archived_events] == ["answer.delta", "turn.completed"]
    assert not (turns_dir / "turn-0002.json").exists()


def test_archive_resume_handles_post_crash_compaction_and_rejects_tamper_before_truncating_messages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import loopx.capabilities.native_chat.session_archive as session_archive_mod

    # Subcase A: crash at archive_published -> second store compacts -> resume succeeds losslessly.
    store_a = _make_store(tmp_path)
    store_b = _make_store(tmp_path)
    session = _create_steward_session(store_a)
    session_id = str(session["session_id"])
    turns_dir = store_a._session_dir(session_id) / "turns"
    for idx in range(2, 7):
        turn_id = f"turn-{idx:04d}"
        _seed_terminal_turn(
            store_a,
            session_id,
            turn_id,
            completed_at=f"2026-12-01T00:0{idx}:00Z",
            with_events=False,
        )
        (turns_dir / f"{turn_id}.events.jsonl").write_text(
            "".join(
                [
                    json.dumps({"event_id": f"d-{turn_id}", "sequence": 1, "kind": "answer.delta", "payload": {"text": "hi"}})
                    + "\n",
                    json.dumps({"event_id": f"c-{turn_id}", "sequence": 2, "kind": "turn.completed", "payload": {}})
                    + "\n",
                ]
            ),
            encoding="utf-8",
        )
        store_a.append_message(session_id, role="user", text=f"msg {idx}", turn_id=turn_id)

    real_write_bytes_atomic = session_archive_mod.write_bytes_atomic

    def _fail_messages_write(path: Path, content: bytes, **kwargs) -> None:
        if path.name == "messages.jsonl":
            raise OSError("simulated crash before messages.jsonl truncation")
        real_write_bytes_atomic(path, content, **kwargs)

    with monkeypatch.context() as mp:
        mp.setattr(session_archive_mod, "write_bytes_atomic", _fail_messages_write)
        with pytest.raises(OSError, match="simulated crash"):
            store_a.archive_session_history(
                session_id,
                retain_messages=2,
                retain_turns=2,
                archive_id="archive-post-crash-compact",
            )

    compacted_after_crash = store_b.compact_completed_events(older_than_hours=0.0)
    assert compacted_after_crash >= 3

    resumed = store_a.archive_session_history(
        session_id,
        retain_messages=2,
        retain_turns=2,
        archive_id="archive-post-crash-compact",
    )
    assert resumed["commit_phase"] == "committed"
    archived_events = [
        json.loads(line)
        for line in (
            store_a._session_dir(session_id)
            / "archives"
            / "archive-post-crash-compact"
            / "turns"
            / "turn-0002.events.jsonl"
        )
        .read_text(encoding="utf-8")
        .splitlines()
        if line.strip()
    ]
    assert [row["kind"] for row in archived_events] == ["answer.delta", "turn.completed"]

    # Subcase B: unrelated metadata tamper at archive_published must fail BEFORE truncating messages.jsonl.
    runtime_b = tmp_path / "runtime_tamper"
    store_tamper = ChatSessionStore(runtime_b, startup_maintenance=False)
    s2 = _create_steward_session(store_tamper)
    sid2 = str(s2["session_id"])
    for idx in range(2, 7):
        turn_id = f"turn-{idx:04d}"
        _seed_terminal_turn(
            store_tamper,
            sid2,
            turn_id,
            completed_at=f"2026-12-01T00:0{idx}:00Z",
        )
        store_tamper.append_message(sid2, role="user", text=f"m{idx}", turn_id=turn_id)

    messages_path = store_tamper._session_dir(sid2) / "messages.jsonl"
    original_messages = messages_path.read_bytes()

    with monkeypatch.context() as mp:
        mp.setattr(session_archive_mod, "write_bytes_atomic", _fail_messages_write)
        with pytest.raises(OSError, match="simulated crash"):
            store_tamper.archive_session_history(
                sid2,
                retain_messages=2,
                retain_turns=2,
                archive_id="archive-tamper-before-truncate",
            )

    turn_path = store_tamper._session_dir(sid2) / "turns" / "turn-0002.json"
    tampered = json.loads(turn_path.read_text(encoding="utf-8"))
    tampered["error"] = "unexpected_mutation"
    turn_path.write_text(json.dumps(tampered), encoding="utf-8")

    with pytest.raises(ValueError, match="metadata changed after archive publish"):
        store_tamper.archive_session_history(
            sid2,
            retain_messages=2,
            retain_turns=2,
            archive_id="archive-tamper-before-truncate",
        )
    assert messages_path.read_bytes() == original_messages
    manifest = json.loads(
        (
            store_tamper._session_dir(sid2)
            / "archives"
            / "archive-tamper-before-truncate"
            / "manifest.json"
        ).read_text(encoding="utf-8")
    )
    assert manifest["commit_phase"] == "archive_published"
