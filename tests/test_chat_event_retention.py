from __future__ import annotations

from datetime import datetime, timedelta, timezone
import gc
import json
from pathlib import Path
import threading
from urllib.request import Request, urlopen

import pytest

import loopx.chat.store as chat_store
from loopx.chat.store import CHAT_TURN_SCHEMA_VERSION, ChatSessionStore


def _write_completed_turn(root: Path, *, with_events: bool = True) -> tuple[Path, Path]:
    turn_path = root / "chat" / "sessions" / "session" / "turns" / "turn.json"
    turn_path.parent.mkdir(parents=True, exist_ok=True)
    turn_path.write_text(
        json.dumps(
            {
                "schema_version": CHAT_TURN_SCHEMA_VERSION,
                "session_id": "session",
                "turn_id": "turn",
                "status": "completed",
                "completed_at": (
                    datetime.now(timezone.utc) - timedelta(days=2)
                ).isoformat(),
            }
        ),
        encoding="utf-8",
    )
    event_path = turn_path.with_name("turn.events.jsonl")
    if with_events:
        rows = [
            {"kind": "answer.delta", "sequence": 1, "event_id": "1"},
            {"kind": "turn.completed", "sequence": 2, "event_id": "2"},
        ]
        event_path.write_text(
            "\n".join(json.dumps(row) for row in rows) + "\n",
            encoding="utf-8",
        )
    return turn_path, event_path


def test_completed_replay_reuses_log_until_an_external_append(tmp_path: Path, monkeypatch) -> None:
    store = ChatSessionStore(tmp_path)
    key = ("session", "turn")
    store.append_event(*key, kind="assistant.delta", payload={"text": "visible"}, buffered=True)
    store.append_event(*key, kind="turn.completed", payload={})
    assert key not in store._event_cache._entries
    reads = []
    read = chat_store._read_jsonl

    def counted(path):
        reads.append(path)
        return read(path)

    monkeypatch.setattr(chat_store, "_read_jsonl", counted)
    for _ in range(5):
        assert [row["sequence"] for row in store.events_after(*key, "0")] == [1, 2]
    assert len(reads) == 1
    other = ChatSessionStore(tmp_path)
    other.append_event(*key, kind="turn.completed", payload={"recovered": True})
    assert [row["sequence"] for row in store.events_after(*key, "2")] == [3]
    assert len(reads) == 2  # initial read plus invalidated reader (TS writer reads inside Node)


def test_event_flush_retry_after_durable_fsync_keeps_distinct_identical_events(
    tmp_path: Path, monkeypatch,
) -> None:
    store = ChatSessionStore(tmp_path)
    key = ("session", "turn")
    monkeypatch.setattr(chat_store, "utc_now", lambda: "2026-10-05T00:00:00Z")
    first = store.append_event(
        *key, kind="assistant.delta", payload={"text": "same"}, buffered=True
    )
    second = store.append_event(
        *key, kind="assistant.delta", payload={"text": "same"}, buffered=True
    )
    import loopx.chat.event_cache as event_cache_mod

    real_transact = event_cache_mod.chat_store_transact
    failed = False

    def uncertain_batch(runtime_root: Path, op: str, params=None, **kwargs):
        nonlocal failed
        result = real_transact(runtime_root, op, params, **kwargs)
        if op == "event.append_batch" and not failed:
            failed = True
            raise OSError("fsync completed, but its result was lost")
        return result

    monkeypatch.setattr(event_cache_mod, "chat_store_transact", uncertain_batch)
    with pytest.raises(OSError, match="result was lost"):
        store.flush_events(*key)

    event_path = store._event_path(*key)
    assert [row["sequence"] for row in chat_store._read_jsonl(event_path)] == [1, 2]
    assert store.flush_events(*key) == 0
    replay = ChatSessionStore(tmp_path).events_after(*key, None)
    assert [row["sequence"] for row in replay] == [1, 2]
    assert [row["payload"] for row in replay] == [{"text": "same"}, {"text": "same"}]
    assert [first["sequence"], second["sequence"]] == [1, 2]
    assert store.events_after(*key, None) == replay
    assert all("_append_id" not in row for row in replay)
    _write_completed_turn(tmp_path, with_events=False)

    from http.client import HTTPConnection
    from threading import Thread
    from types import SimpleNamespace
    from loopx.chat.server import ChatHTTPServer, ChatRequestHandler

    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.verbose = False
    server.chat_store = store
    # This retention test builds a bare server; the events entry point asks the
    # runtime owner to reconcile a dead worker, which is covered separately.
    server.runtime_controller = SimpleNamespace(
        recover_exited_turn=lambda *args: None, owns_turn_worker=lambda *_: False, close=lambda: None,
    )
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    connection = HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
    try:
        connection.request("GET", "/api/chat/sessions/session/turns/turn/events")
        response = connection.getresponse()
        body = response.read().decode("utf-8")
        assert response.status == 200
        assert response.getheader("Content-Type") == "text/event-stream; charset=utf-8"
        assert [line for line in body.splitlines() if line.startswith("id: ")] == [
            "id: 1", "id: 2",
        ]
        data = [
            json.loads(line[6:])
            for line in body.splitlines()
            if line.startswith("data: ")
        ]
        assert [row["sequence"] for row in data] == [1, 2]
        assert all("_append_id" not in row for row in data)
    finally:
        connection.close()
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def test_failed_flush_does_not_resurrect_events_after_other_store_compacts(
    tmp_path: Path, monkeypatch,
) -> None:
    store = ChatSessionStore(tmp_path)
    _write_completed_turn(tmp_path, with_events=False)
    key = ("session", "turn")
    delta = store.append_event(
        *key, kind="assistant.delta", payload={"text": "late"}, buffered=True
    )
    terminal = store.append_event(*key, kind="turn.completed", payload={}, buffered=True)
    import loopx.chat.event_cache as event_cache_mod

    real_transact = event_cache_mod.chat_store_transact
    failed = False

    def durable_then_lose_result(runtime_root: Path, op: str, params=None, **kwargs):
        nonlocal failed
        result = real_transact(runtime_root, op, params, **kwargs)
        if op == "event.append_batch" and not failed:
            failed = True
            raise OSError("durable write result lost")
        return result

    monkeypatch.setattr(event_cache_mod, "chat_store_transact", durable_then_lose_result)
    with pytest.raises(OSError, match="result lost"):
        store.flush_events(*key)
    path = store._event_path(*key)
    assert [(row["sequence"], row["kind"]) for row in chat_store._read_jsonl(path)] == [
        (1, "assistant.delta"), (2, "turn.completed"),
    ]

    compacting_store = ChatSessionStore(tmp_path)
    assert [row["kind"] for row in compacting_store.events_after(*key, None)] == [
        "turn.completed",
    ]
    assert store.flush_events(*key) == 0
    assert [(row["sequence"], row["kind"]) for row in chat_store._read_jsonl(path)] == [
        (2, "turn.completed"),
    ]
    assert terminal["sequence"] == 2
    assert "sequence" not in delta or delta["sequence"] == 1


def test_failed_flush_keeps_uncertain_events_if_locked_readback_fails(
    tmp_path: Path, monkeypatch,
) -> None:
    store = ChatSessionStore(tmp_path)
    key = ("session", "turn")
    event = store.append_event(*key, kind="assistant.delta", payload={}, buffered=True)
    import loopx.chat.event_cache as event_cache_mod

    real_transact = event_cache_mod.chat_store_transact
    event_path = store._event_path(*key)
    readback_failures = 0
    result_lost = False
    nonempty_appends = 0

    def lose_result(runtime_root: Path, op: str, params=None, **kwargs):
        nonlocal readback_failures, result_lost, nonempty_appends
        if op == "event.append_batch":
            if readback_failures:
                readback_failures -= 1
                raise PermissionError("readback temporarily unavailable")
            p = params or {}
            if p.get("events"):
                nonempty_appends += 1
            result = real_transact(runtime_root, op, params, **kwargs)
            if not result_lost:
                result_lost = True
                readback_failures = 1
                raise OSError("append result lost")
            return result
        return real_transact(runtime_root, op, params, **kwargs)

    monkeypatch.setattr(event_cache_mod, "chat_store_transact", lose_result)
    with pytest.raises(OSError, match="append result lost"):
        store.flush_events(*key)
    persisted_size = event_path.stat().st_size
    with pytest.raises(PermissionError, match="readback temporarily unavailable"):
        store.flush_events(*key)
    assert event_path.stat().st_size == persisted_size
    assert nonempty_appends == 1
    assert store.flush_events(*key) == 0
    assert [row["sequence"] for row in chat_store._read_jsonl(event_path)] == [1]
    assert [row["sequence"] for row in store.events_after(*key, None)] == [1]
    assert event["sequence"] == 1


def test_event_flush_retry_after_partial_batch_and_concurrent_writer(
    tmp_path: Path, monkeypatch,
) -> None:
    store = ChatSessionStore(tmp_path)
    key = ("session", "turn")
    first = store.append_event(
        *key, kind="assistant.delta", payload={"text": "first"}, buffered=True
    )
    second = store.append_event(
        *key, kind="assistant.delta", payload={"text": "second"}, buffered=True
    )
    import loopx.chat.event_cache as event_cache_mod

    real_transact = event_cache_mod.chat_store_transact
    failed = False

    def partially_durable(runtime_root: Path, op: str, params=None, **kwargs):
        nonlocal failed
        if op == "event.append_batch" and not failed:
            failed = True
            p = dict(params or {})
            real_transact(runtime_root, op, {**p, "events": list(p.get("events", []))[:1]}, **kwargs)
            raise OSError("batch interrupted after one durable row")
        return real_transact(runtime_root, op, params, **kwargs)

    monkeypatch.setattr(event_cache_mod, "chat_store_transact", partially_durable)
    with pytest.raises(OSError, match="one durable row"):
        store.flush_events(*key)
    assert [
        row["sequence"] for row in chat_store._read_jsonl(store._event_path(*key))
    ] == [1]

    other = ChatSessionStore(tmp_path)
    other.append_event(*key, kind="assistant.delta", payload={"text": "other"})
    assert store.flush_events(*key) == 1
    replay = store.events_after(*key, None)
    assert [(row["sequence"], row["payload"]["text"]) for row in replay] == [
        (1, "first"), (2, "other"), (3, "second"),
    ]
    assert [first["sequence"], second["sequence"]] == [1, 3]
    assert [row["sequence"] for row in store.events_after(*key, "1")] == [2, 3]


def test_event_flush_retry_after_no_write_preserves_once_only_readback(
    tmp_path: Path, monkeypatch,
) -> None:
    store = ChatSessionStore(tmp_path)
    key = ("session", "turn")
    event = store.append_event(*key, kind="turn.completed", payload={}, buffered=True)
    import loopx.chat.event_cache as event_cache_mod

    real_transact = event_cache_mod.chat_store_transact
    failed = False

    def fail_before_write(runtime_root: Path, op: str, params=None, **kwargs):
        nonlocal failed
        if op == "event.append_batch" and not failed:
            failed = True
            raise OSError("write never started")
        return real_transact(runtime_root, op, params, **kwargs)

    monkeypatch.setattr(event_cache_mod, "chat_store_transact", fail_before_write)
    with pytest.raises(OSError, match="write never started"):
        store.flush_events(*key)
    assert chat_store._read_jsonl(store._event_path(*key)) == []
    assert store.flush_events(*key) == 1
    assert [
        row["sequence"] for row in ChatSessionStore(tmp_path).events_after(*key, None)
    ] == [1]
    assert event["sequence"] == 1


def test_completed_replay_evicts_least_recently_used_log(tmp_path: Path) -> None:
    store = ChatSessionStore(tmp_path)
    for i in range(8):
        store.append_event("session", str(i), kind="turn.completed", payload={})
        store.events_after("session", str(i), None)
    store.events_after("session", "0", None)
    store.append_event("session", "8", kind="turn.completed", payload={})
    store.events_after("session", "8", None)
    assert ("session", "0") in store._event_cache._entries
    assert ("session", "1") not in store._event_cache._entries
    assert len(store._event_cache._finished) == 8


@pytest.mark.parametrize("row_count,text_size", [(1, 2 * 1024 * 1024), (4096, 1)])
def test_oversized_completed_log_is_replayable_but_not_retained(
    tmp_path: Path, row_count: int, text_size: int,
) -> None:
    store = ChatSessionStore(tmp_path)
    key = ("session", "large")
    for _ in range(row_count):
        store.append_event(*key, kind="assistant.delta", payload={"text": "x" * text_size}, buffered=True)
    store.append_event(*key, kind="turn.completed", payload={})
    assert len(store.events_after(*key, None)) == row_count + 1
    assert key not in store._event_cache._entries
    assert key not in store._event_cache._finished


def test_completed_replay_budget_is_aggregate(tmp_path: Path) -> None:
    store = ChatSessionStore(tmp_path)
    for turn in ("a", "b", "c"):
        store.append_event("session", turn, kind="assistant.delta", payload={"text": "x" * 800_000}, buffered=True)
        store.append_event("session", turn, kind="turn.completed", payload={})
        store.events_after("session", turn, None)
    assert ("session", "a") not in store._event_cache._entries
    assert set(store._event_cache._finished) == {("session", "b"), ("session", "c")}


def test_old_replay_cannot_retain_a_replaced_snapshot(tmp_path: Path) -> None:
    store = ChatSessionStore(tmp_path)
    key = ("session", "turn")
    store.append_event(*key, kind="turn.completed", payload={})
    store.events_after(*key, None)
    old = store._event_cache._entries[key][1]
    store.append_event(*key, kind="assistant.delta", payload={"text": "continued"})
    store._event_cache.retain_terminal(key, old)
    assert key not in store._event_cache._finished
    assert store.events_after(*key, "1")[0]["kind"] == "assistant.delta"


def test_keyed_locks_are_released_after_callers_drop_them(tmp_path: Path) -> None:
    store = ChatSessionStore(tmp_path)
    session_lock = store._session_lock("session")
    event_lock = store._event_flush_lock(("session", "turn"))

    assert store._session_lock("session") is session_lock
    assert store._event_flush_lock(("session", "turn")) is event_lock

    del session_lock, event_lock
    gc.collect()

    assert "session" not in store._session_locks
    assert ("session", "turn") not in store._event_flush_locks


def test_completed_event_compaction_is_skipped_until_the_file_changes(
    tmp_path: Path,
    monkeypatch,
) -> None:
    turn_path, event_path = _write_completed_turn(tmp_path)
    first = ChatSessionStore(tmp_path)
    turn = json.loads(turn_path.read_text(encoding="utf-8"))

    assert turn["event_compaction_revision"] == list(
        first._event_revision(event_path) or ()
    )
    assert ("session", "turn") not in first._event_cache._entries
    marker = turn["event_compaction_revision"]
    assert first.recovery_events("session", "turn", compaction_revision=marker)
    assert not first.recovery_events("session", "turn", compaction_revision=[])
    assert not first.recovery_events("session", "missing", compaction_revision=[])

    original_read_jsonl = chat_store._read_jsonl

    def reject_redundant_event_read(path: Path):
        if path == event_path:
            raise AssertionError("an unchanged compacted event stream was read again")
        return original_read_jsonl(path)

    monkeypatch.setattr(chat_store, "_read_jsonl", reject_redundant_event_read)
    restarted = ChatSessionStore(tmp_path)

    assert not restarted._event_cache._entries
    assert not restarted._event_flush_locks


def test_completed_event_compaction_marker_is_invalidated_by_a_new_event(
    tmp_path: Path,
) -> None:
    turn_path, event_path = _write_completed_turn(tmp_path)
    initial = ChatSessionStore(tmp_path)
    old = json.loads(turn_path.read_text(encoding="utf-8"))["event_compaction_revision"]
    with event_path.open("a", encoding="utf-8") as handle:
        handle.write(
            json.dumps({"kind": "answer.delta", "sequence": 3, "event_id": "3"})
        )
        handle.write("\n")

    assert not initial.recovery_events("session", "turn", compaction_revision=old)
    restarted = ChatSessionStore(tmp_path)
    rows = chat_store._read_jsonl(event_path)
    turn = json.loads(turn_path.read_text(encoding="utf-8"))

    assert [row["kind"] for row in rows] == ["turn.completed"]
    assert turn["event_compaction_revision"] == list(
        restarted._event_revision(event_path) or ()
    )
    assert ("session", "turn") not in restarted._event_cache._entries


def test_missing_event_stream_is_marked_without_retaining_empty_state(
    tmp_path: Path,
) -> None:
    turn_path, _event_path = _write_completed_turn(tmp_path, with_events=False)

    store = ChatSessionStore(tmp_path)
    turn = json.loads(turn_path.read_text(encoding="utf-8"))

    assert turn["event_compaction_revision"] == []
    assert not store._event_cache._entries
    assert not store._event_flush_locks


def test_compaction_marker_does_not_make_legacy_terminal_turns_unreadable(
    tmp_path: Path,
) -> None:
    turn_path, event_path = _write_completed_turn(tmp_path)
    turn = json.loads(turn_path.read_text(encoding="utf-8"))
    turn.pop("schema_version")
    turn_path.write_text(json.dumps(turn), encoding="utf-8")

    store = ChatSessionStore(tmp_path)
    persisted = json.loads(turn_path.read_text(encoding="utf-8"))

    assert persisted["event_compaction_revision"] == list(
        store._event_revision(event_path) or ()
    )
    assert [row["event_id"] for row in store.events_after("session", "turn", None)] == ["2"]


@pytest.mark.parametrize("kind", ["turn.completed", "turn.interrupted", "turn.failed"])
def test_compaction_retains_only_verified_step_outcomes_on_original_terminal(tmp_path: Path, kind: str) -> None:
    _write_completed_turn(tmp_path, with_events=False)
    store = ChatSessionStore(tmp_path, compact_on_init=False)
    session, turn = "session", "turn"

    def phase(step: dict) -> dict:
        return store.append_event(session, turn, kind="agent.phase", payload={"label": "temporary label", "step": step})

    running = phase({"id": "command-1", "kind": "command", "state": "running", "title": "temporary title"})
    phase({"id": "command-1", "kind": "command", "state": "failed", "exit_code": 7, "detail": "temporary detail"})
    phase({"id": "no-outcome", "kind": "tool", "state": "running"})
    phase({"id": "bad", "kind": "tool", "state": []})
    phase({"id": "/private/invalid", "kind": "tool", "state": "completed"})
    phase({"id": "search-1", "kind": "search", "state": "completed", "exit_code": True})
    terminal = store.append_event(session, turn, kind=kind, payload={"original": "terminal"})
    assert store.compact_completed_events(older_than_hours=0) == 1

    reopened = ChatSessionStore(tmp_path, compact_on_init=False)
    replay = reopened.events_after(session, turn, running["event_id"], terminal_kind=kind)
    assert replay == [{**terminal, "step_outcomes": [
        {"id": "command-1", "kind": "command", "state": "failed", "exit_code": 7},
        {"id": "search-1", "kind": "search", "state": "completed"},
    ]}]
    assert "temporary" not in reopened._event_path(session, turn).read_text(encoding="utf-8")
    assert reopened.events_after(session, turn, terminal["event_id"], terminal_kind=kind) == []
    assert reopened.events_after(session, turn, "999") == []
    assert reopened.events_after(session, turn, "999", terminal_kind=kind) == [{**replay[0], "replay_after": "999"}]
    assert reopened.events_after(session, "other-turn", "999", terminal_kind=kind) == []
    assert reopened.compact_completed_events(older_than_hours=0) == 0
    late = reopened.append_event(session, turn, kind="agent.phase", payload={"label": "late progress"})
    assert reopened.events_after(session, turn, terminal["event_id"], terminal_kind=kind) == [late]
    assert reopened.events_after(session, turn, late["event_id"], terminal_kind=kind) == []
    assert reopened.events_after(session, turn, late["event_id"], terminal_kind=kind, awaiting_terminal=True) == [
        {**replay[0], "replay_after": late["event_id"]},
    ]
    other_kind = "turn.interrupted" if kind == "turn.completed" else "turn.completed"
    assert reopened.events_after(session, turn, late["event_id"], terminal_kind=other_kind, awaiting_terminal=True) == []
    assert reopened.events_after(session, turn, late["event_id"], awaiting_terminal=True) == []
    assert reopened.events_after(session, turn, "999", terminal_kind=kind) == [{**replay[0], "replay_after": "999"}]
    assert reopened.events_after(session, turn, "999", terminal_kind="turn.unverified") == []



def test_compacted_step_checkpoint_is_bounded_and_keeps_latest_terminal_observations(tmp_path: Path) -> None:
    _write_completed_turn(tmp_path, with_events=False)
    store = ChatSessionStore(tmp_path, compact_on_init=False)
    for index in range(82):
        store.append_event("session", "turn", kind="agent.phase", buffered=True, payload={
            "step": {"id": str(index), "kind": "tool", "state": "completed"},
        })
    store.append_event("session", "turn", kind="turn.completed", payload={})
    assert store.compact_completed_events(older_than_hours=0) == 1
    (terminal,) = store.events_after("session", "turn", None)
    assert [step["id"] for step in terminal["step_outcomes"]] == [str(i) for i in range(2, 82)]


def test_http_pending_reader_recovers_terminal_despite_later_diagnostics(tmp_path: Path) -> None:
    from loopx.chat.runtime import ChatRuntimeController
    from loopx.chat.server import ChatHTTPServer, ChatRequestHandler

    _write_completed_turn(tmp_path, with_events=False)
    store = ChatSessionStore(tmp_path, compact_on_init=False)
    session, turn = "session", "turn"
    for _ in range(6):
        store.append_event(session, turn, kind="answer.delta", payload={"text": "draft"})
    store.append_event(session, turn, kind="agent.phase", payload={
        "step": {"id": "check", "kind": "command", "state": "failed", "exit_code": 7},
    })
    terminal = store.append_event(session, turn, kind="turn.completed", payload={"response": {"message": "original answer"}})
    assert terminal["event_id"] == "8"
    assert store.compact_completed_events(older_than_hours=0) == 1

    runtime = ChatRuntimeController(store=store, codex_bin="unused")
    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.chat_store, server.runtime_controller, server.verbose = store, runtime, False
    server.runtime_root, server.registry_path = tmp_path, None
    serving = threading.Thread(target=server.serve_forever, daemon=True)
    serving.start()
    url = f"http://127.0.0.1:{server.server_port}/api/chat/sessions/{session}/turns/{turn}/events"

    def read(query: str, header_cursor: str | None = None) -> list[dict]:
        request = Request(url + query, headers={"Last-Event-ID": header_cursor} if header_cursor else {})
        with urlopen(request, timeout=5) as response:
            events = []
            for line in response:
                if line.startswith(b"data: "):
                    events.append(json.loads(line[6:]))
                    assert len(events) <= 3, "the stream repeated a saved event"
            return events

    try:
        first = store.append_event(session, turn, kind="agent.phase", payload={"label": "first diagnostic"})
        assert first["event_id"] == "9"
        for cursor in ("8", "9", "10"):
            recovered, = read(f"?after={cursor}&recover=terminal")
            assert (recovered["kind"], recovered["event_id"], recovered["replay_after"]) == ("turn.completed", "8", cursor)
            assert recovered["payload"] == terminal["payload"]
            assert recovered["step_outcomes"] == [{"id": "check", "kind": "command", "state": "failed", "exit_code": 7}]
        assert read("?after=9") == []
        second = store.append_event(session, turn, kind="agent.phase", payload={"label": "second diagnostic"})
        assert second["event_id"] == "10"
        recovered, = read("?after=7&recover=terminal", header_cursor="9")
        assert recovered["event_id"] == "8" and recovered["replay_after"] == "9"
        assert [e["event_id"] for e in read("?after=9")] == ["10"]
        assert read("?after=10") == []
        fresh, = read("?after=7&recover=terminal")
        assert fresh["event_id"] == "8" and "replay_after" not in fresh
        assert [e["event_id"] for e in read("?after=0")] == ["8", "9", "10"]
    finally:
        server.shutdown()
        serving.join(timeout=5)
        server.server_close()
        runtime.close()


def test_compaction_acknowledges_pages_across_sessions_before_advancing(tmp_path, monkeypatch):
    from loopx.chat import event_cache

    turn, events = _write_completed_turn(tmp_path)
    for sid in ("aaa", "zzz"):
        folder = turn.parents[2] / sid / "turns"
        folder.mkdir(parents=True)
        (folder / turn.name).write_text(turn.read_text().replace('"session"', f'"{sid}"'))
        (folder / events.name).write_bytes(events.read_bytes())
    store = ChatSessionStore(tmp_path, startup_maintenance=False, compact_on_init=False)
    original = event_cache.chat_store_transact
    pages = []

    def small(root, op, params, **kwargs):
        assert op == "event.compact_completed"
        if pages:
            assert pages[-1]["next_after"] == params["after"]
        page = original(root, op, {**params, "page_size": 1}, **kwargs)
        pages.append(page)
        return page

    monkeypatch.setattr(event_cache, "chat_store_transact", small)
    assert store.compact_completed_events() == 3
    assert [key[0] for page in pages for key in page["dropped_keys"]] == ["aaa", "session", "zzz"]
    assert "next_after" not in pages[-1]
    pages.clear()
    assert store.compact_completed_events() == 0
    assert not any(page["dropped_keys"] for page in pages)
    monkeypatch.setattr(event_cache, "chat_store_transact", lambda *a, **kw: pages[0])
    with pytest.raises(ValueError, match="did not advance"):
        store.compact_completed_events()


def test_quiet_stream_observes_replacement_without_loading_each_tick(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from loopx.chat import server as server_module
    from loopx.chat.runtime import ChatRuntimeController
    from loopx.chat.server import ChatHTTPServer, ChatRequestHandler

    path, _ = _write_completed_turn(tmp_path, with_events=False)
    done = path.read_bytes()
    path.write_text(json.dumps(dict(json.loads(done), status="running")))
    store = ChatSessionStore(tmp_path, startup_maintenance=False, compact_on_init=False)
    runtime = ChatRuntimeController(store=store, codex_bin="unused")
    monkeypatch.setattr(runtime, "recover_exited_turn", lambda *_: None)
    original, loads, ticks = store.load_turn, [], []

    def load(*args):
        turn = original(*args)
        loads.append(turn["status"])
        return turn

    def events(*args, **kwargs):
        ticks.append(kwargs["terminal_kind"])
        if len(ticks) == 5:
            replacement = path.with_suffix(".new")
            replacement.write_bytes(done)
            replacement.replace(path)
        return []

    clock = SimpleNamespace(monotonic=lambda: len(ticks) * 0.05, sleep=lambda _: None)
    monkeypatch.setattr(server_module, "time", clock)
    monkeypatch.setattr(store, "load_turn", load)
    monkeypatch.setattr(store, "events_after", events)
    with ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler) as server:
        server.chat_store, server.runtime_controller, server.verbose = store, runtime, False
        server.runtime_root, server.registry_path = tmp_path, None
        serving = threading.Thread(target=server.serve_forever, daemon=True)
        serving.start()
        try:
            url = f"http://127.0.0.1:{server.server_port}/api/chat/sessions/session/turns/turn/events"
            with urlopen(url, timeout=5) as response:
                assert response.read() == b""
            assert loads == ["running", "completed"]
            assert ticks == [None] * 5 + ["turn.completed"] * 2
        finally:
            server.shutdown()
            serving.join(timeout=5)
            runtime.close()


@pytest.mark.parametrize(("query", "finish"), [
    ("", "during_read"), ("?after=1", "during_read"), ("?after=1&recover=terminal", "during_read"),
    ("", "after_stream"), ("?after=1", "without_event"),
])
def test_stream_drains_failure_published_during_empty_read(tmp_path, monkeypatch, query, finish):
    from loopx.chat.runtime import ChatRuntimeController
    from loopx.chat.server import ChatHTTPServer, ChatRequestHandler
    from test_chat_ordinary_project import serving_chat

    path, _ = _write_completed_turn(tmp_path, with_events=False)
    path.write_text(json.dumps(dict(json.loads(path.read_bytes()), status="failed")))
    store = ChatSessionStore(tmp_path, startup_maintenance=False, compact_on_init=False)
    key = ("session", "turn")
    store.append_event(*key, kind="turn.queued", payload={})
    runtime = ChatRuntimeController(store=store, codex_bin="unused")
    done = runtime.turn_done_events[key] = threading.Event()
    other = runtime.turn_done_events[("session", "other")] = threading.Event()
    read = store.events_after

    published = False

    def publish_after_snapshot(*args, **kwargs):
        nonlocal published
        rows = read(*args, **kwargs)
        if not rows and not published and not done.is_set():
            # Interleave the writer between the suffix snapshot and the EOF decision.
            if finish != "without_event":
                store.append_event(*key, kind="turn.failed", payload={"error_code": "runtime_error"})
                published = True
            if finish != "after_stream":
                runtime._release_done_event(key, done)
        return rows

    monkeypatch.setattr(store, "events_after", publish_after_snapshot)
    server = ChatHTTPServer(("127.0.0.1", 0), ChatRequestHandler)
    server.chat_store, server.runtime_controller, server.verbose = store, runtime, False
    server.runtime_root, server.registry_path = tmp_path, None
    try:
        with serving_chat(server):
            url = f"http://127.0.0.1:{server.server_port}/api/chat/sessions/session/turns/turn/events"
            with urlopen(url + query, timeout=5) as response:
                rows = [json.loads(line[6:]) for line in response if line.startswith(b"data: ")]
            if finish == "without_event":
                assert not rows  # A status alone cannot supply an event.
                return
            expected = [] if query else [("1", "turn.queued")]
            assert [(row["event_id"], row["kind"]) for row in rows] == [*expected, ("2", "turn.failed")]
            assert rows[-1]["payload"]["error_code"] == "runtime_error"
    finally:
        done.set()
        other.set()
        runtime.close()
