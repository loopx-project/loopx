"""File-backed parity at the real queue/control readers, including invalidation."""
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from loopx.chat_store import ChatSessionStore, _atomic_write_json
from loopx.capabilities.native_chat.external_conversations import ChatExternalConversations
from loopx.capabilities.native_chat.file_discovery import FileChatDiscovery
from loopx.extensions.lark.private_delivery_discovery import PrivateDeliveryDiscovery


@pytest.fixture
def original_store(tmp_path):
    store = ChatSessionStore(tmp_path, startup_maintenance=False)
    session = store.create_session(goal_id="goal-one", agent_id="codex",
        executor_endpoint_id="codex", adapter_kind="codex_app_server",
        upstream_thread_id="thread-one", upstream_mode="chat")
    return store, session["session_id"]


def _turn(store, sid, client, status):
    turn, _ = store.create_turn(sid, client_turn_id=client, message="Original input")
    store.update_turn(sid, turn["turn_id"], status=status)
    store.update_session(sid, active_turn_id=None)
    return turn["turn_id"]


def test_terminal_history_stays_out_of_warm_queue_body_reads(original_store, monkeypatch):
    store, sid = original_store
    terminal = [_turn(store, sid, f"history-{i}", "completed") for i in range(12)]
    pending = _turn(store, sid, "pending", "queued")
    assert [t["turn_id"] for t in store.queued_turns(sid)] == [pending]
    reads = []
    original = Path.read_text

    def read(path, *args, **kwargs):
        if path.parent.name == "turns":
            reads.append(path.stem)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", read)
    assert [t["turn_id"] for t in store.queued_turns(sid, strict=True)] == [pending]
    assert not set(terminal) & set(reads)
    assert pending in reads
    # Exact reads retain complete fresh records, independent of the hint.
    assert store.load_turn(sid, terminal[0])["message"] == "Original input"


@pytest.mark.parametrize("replace", [False, True])
def test_rewritten_terminal_turn_is_visible_even_with_preserved_mtime(original_store, replace):
    store, sid = original_store
    tid = _turn(store, sid, "original", "failed")
    assert store.queued_turns(sid, strict=True) == []
    path = store._turn_path(sid, tid)
    stamp = path.stat()
    value = store.load_turn(sid, tid)
    value["status"] = "queued"
    if replace:
        _atomic_write_json(path, value)
    else:
        path.write_text(json.dumps(value))
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert [t["turn_id"] for t in store.queued_turns(sid, strict=True)] == [tid]


def test_new_queued_input_and_active_exclusion_stay_fresh(original_store):
    store, sid = original_store
    _turn(store, sid, "old", "completed")
    assert store.queued_turns(sid) == []
    tid = _turn(store, sid, "new", "queued")
    assert [t["turn_id"] for t in store.queued_turns(sid)] == [tid]
    store.update_session(sid, active_turn_id=tid)
    assert store.queued_turns(sid) == []


def test_web_input_references_follow_append_and_same_mtime_replacement(original_store):
    store, sid = original_store
    discovery = PrivateDeliveryDiscovery(store.root / "lark-private-deliveries")
    message = store.append_message(sid, role="user", origin="web", turn_id="original", text="App body")
    assert discovery.web_input_turn_refs(store, sid) == [(message["message_id"], "original")]
    newer = store.append_message(sid, role="user", origin="web", turn_id="new", text="Second App input")
    assert discovery.web_input_turn_refs(store, sid) == [(message["message_id"], "original"), (newer["message_id"], "new")]
    journal = store.sessions_root / sid / "messages.jsonl"
    stamp = journal.stat()
    replacement = journal.with_suffix(".replacement")
    replacement.write_text(json.dumps({**newer, "origin": "lark"}) + "\n")
    os.utime(replacement, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    replacement.replace(journal)
    assert discovery.web_input_turn_refs(store, sid) == []


def test_concurrent_first_queue_observations_do_not_change_selection(original_store):
    store, sid = original_store
    _turn(store, sid, "history", "completed")
    tid = _turn(store, sid, "pending", "queued")
    with ThreadPoolExecutor(max_workers=2) as pool:
        rows = list(pool.map(lambda _: store.queued_turns(sid, strict=True), range(2)))
    assert [[turn["turn_id"] for turn in result] for result in rows] == [[tid], [tid]]


@pytest.mark.parametrize("fault", ["malformed", "foreign-session", "invalid-status"])
def test_warmed_terminal_does_not_hide_strict_read_failures(original_store, fault):
    store, sid = original_store
    tid = _turn(store, sid, "old", "completed")
    assert store.queued_turns(sid, strict=True) == []
    path = store._turn_path(sid, tid)
    value = store.load_turn(sid, tid)
    if fault == "malformed":
        path.write_text("{")
    else:
        value["session_id" if fault == "foreign-session" else "status"] = "foreign"
        _atomic_write_json(path, value)
    with pytest.raises(OSError, match="Queued Turn state"):
        store.queued_turns(sid, strict=True)


def _core(tmp_path):
    controller = SimpleNamespace(store=SimpleNamespace(root=tmp_path),
        project_contexts=SimpleNamespace(conversation_bindings=SimpleNamespace()))
    core = ChatExternalConversations(controller)
    core.root.mkdir()
    return core


def test_source_controls_reuse_only_fields_and_keep_stop_and_new_changes(tmp_path, monkeypatch):
    import loopx.capabilities.native_chat.external_conversations as module

    core = _core(tmp_path)
    source = {"source_ref": "original", "sender_ref": "owner"}
    first = {"binding_id": "binding", "source": source, "command": None,
             "created_at": "2026-01-01T00:00:00+00:00", "message": "BODY" * 1000}
    path = core.root / ("a" * 24 + ".json")
    _atomic_write_json(path, first)
    expected = [{key: value for key, value in first.items() if key != "message"}]
    assert core.source_controls() == expected
    original = module._read_json
    reads = []

    def read(path):
        reads.append(path)
        return original(path)

    monkeypatch.setattr(module, "_read_json", read)
    view = core.source_controls()
    assert view == expected and reads == []
    view[0]["source"]["source_ref"] = "mutated"
    assert core.source_controls() == expected
    row = {"binding_id": "binding", "source": source, "created_at": first["created_at"]}
    assert not core._source_stop_observed(row, {"status": "failed"}, [])
    _atomic_write_json(path, {**first, "command": "stop"})
    assert core._source_stop_observed(row, {"status": "failed"}, [])
    assert reads == [path]
    # A new independent source is still observed; it does not stop this input.
    other = core.root / ("b" * 24 + ".json")
    _atomic_write_json(other, {**first, "source": {"source_ref": "other"}, "command": "new"})
    path.unlink()
    assert not core._source_stop_observed(row, {"status": "failed"}, [])
    assert core.source_controls() == [{key: value for key, value in original(other).items() if key != "message"}]
    assert core.pending()[0]["message"] == first["message"]


def test_changed_during_read_is_not_saved_as_an_unchanged_hint(tmp_path):
    path = tmp_path / "journal.json"
    path.write_text('{"value":1}')
    discovery = FileChatDiscovery()
    reads = []

    def read(path):
        row = json.loads(path.read_text())
        reads.append(row)
        if len(reads) == 1:
            _atomic_write_json(path, {"value": 2})
        return row

    def observe():
        return list(discovery.rows(tmp_path, [path], read=read, project=lambda _p, row: row))

    assert observe()[0][1] == {"value": 1}
    assert observe()[0][1] == {"value": 2}
    assert observe()[0][1] == {"value": 2}
    assert len(reads) == 2


def test_transient_empty_read_cannot_hide_an_unchanged_stop(tmp_path, monkeypatch):
    import loopx.capabilities.native_chat.external_conversations as module

    core = _core(tmp_path)
    source = {"source_ref": "original", "sender_ref": "owner"}
    control = {"binding_id": "binding", "source": source, "command": "stop",
               "created_at": "2026-01-01T00:00:00+00:00"}
    _atomic_write_json(core.root / ("a" * 24 + ".json"), control)
    original, reads = module._read_json, []

    def read(path):
        reads.append(path)
        return {} if len(reads) == 1 else original(path)

    monkeypatch.setattr(module, "_read_json", read)
    assert core.source_controls() == [{}]
    # No file write or timestamp change between the failed and healthy reads.
    assert core.source_controls() == [control]
    assert len(reads) == 2


def test_unavailable_stat_uses_original_reader_instead_of_saved_view(tmp_path, monkeypatch):
    path = tmp_path / "journal.json"
    path.write_text('{"value":1}')
    discovery = FileChatDiscovery()

    def observe():
        return list(discovery.rows(tmp_path, [path], read=lambda p: json.loads(p.read_text()),
                                  project=lambda _p, row: row))

    assert observe()[0][1] == {"value": 1}
    path.unlink()
    with pytest.raises(FileNotFoundError):
        observe()


def test_windows_creation_clock_does_not_hide_same_size_preserved_stamp_stop(tmp_path, monkeypatch):
    import loopx.capabilities.native_chat.file_discovery as discovery_module

    core = _core(tmp_path)
    source = {"source_ref": "original", "sender_ref": "owner"}
    first = {"binding_id": "binding", "source": source, "command": None,
             "created_at": "2026-01-01T00:00:00+00:00", "padding": "aa"}
    path = core.root / ("a" * 24 + ".json")
    before = json.dumps(first)
    path.write_text(before)
    stamp, original_stat = path.stat(), Path.stat
    # Simulate Windows' creation clock and an in-place, same-size rewrite that
    # preserves mtime. Other filesystem operations retain their actual stat.
    monkeypatch.setattr(discovery_module, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(Path, "stat", lambda p, *a, **k: stamp if p == path else original_stat(p, *a, **k))
    assert core.source_controls()[0]["command"] is None
    after = json.dumps({**first, "command": "stop", "padding": ""})
    assert len(before.encode()) == len(after.encode())
    path.write_text(after)
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    row = {"binding_id": "binding", "source": source, "created_at": first["created_at"]}
    assert core._source_stop_observed(row, {"status": "failed"}, [])


def test_private_reply_discovery_uses_the_same_windows_fresh_read_fallback(tmp_path, monkeypatch):
    import loopx.capabilities.native_chat.file_discovery as discovery_module
    from loopx.extensions.lark.private_delivery_discovery import PrivateDeliveryDiscovery

    path = tmp_path / ("a" * 24 + ".json")
    row = {"status": "delivered", "request_ref": "a" * 24, "binding_id": "binding",
           "session_id": "session", "turn_id": "turn", "event": {"chat_type": "p2p"}}
    path.write_text(json.dumps(row))
    stamp, original_stat = path.stat(), Path.stat
    monkeypatch.setattr(discovery_module, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(Path, "stat", lambda p, *a, **k: stamp if p == path else original_stat(p, *a, **k))
    discovery = PrivateDeliveryDiscovery(tmp_path)
    assert list(discovery.rows())[0][1]["binding_id"] == "binding"
    path.write_text(json.dumps({**row, "binding_id": "changed"}))
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    assert list(discovery.rows())[0][1]["binding_id"] == "changed"


def test_large_terminal_turn_header_probe_and_strict_fallback(original_store, monkeypatch):
    import loopx.chat_store as chat_store_mod

    store, sid = original_store
    payload_attachment = [{"mime_type": "image/png", "data_url": "data:image/png;base64," + ("A" * 16384)}]
    turn, _ = store.create_queued_turn(
        sid, client_turn_id="large-terminal", message="Look at image", attachments=payload_attachment,
    )
    tid = turn["turn_id"]
    store.update_turn(sid, tid, status="completed", response={"text": "ok"})
    store.update_session(sid, active_turn_id=None)
    assert store._turn_path(sid, tid).stat().st_size > 4096

    fresh_store = ChatSessionStore(store.root.parent, startup_maintenance=False)
    full_reads = []
    orig_read_json = chat_store_mod._read_json

    def tracking_read(path):
        if path.parent.name == "turns":
            full_reads.append(path.stem)
        return orig_read_json(path)

    monkeypatch.setattr(chat_store_mod, "_read_json", tracking_read)
    # Cold miss uses header probe and avoids full 16KB json parse.
    assert fresh_store.turn_for_client(sid, "nonexistent-client") is None
    assert full_reads == []

    # Matching client_turn_id validates and returns the complete record via full read.
    matched = fresh_store.turn_for_client(sid, "large-terminal")
    assert matched is not None and matched["turn_id"] == tid
    assert matched["attachments"][0]["data_url"] == payload_attachment[0]["data_url"]
    assert full_reads == [tid]

    # Strict queue scan still rejects a truncated/corrupted large terminal turn file.
    turn_path = fresh_store._turn_path(sid, tid)
    raw = turn_path.read_bytes()
    turn_path.write_bytes(raw[:-5])
    with pytest.raises(OSError, match="Queued Turn state"):
        fresh_store.queued_turns(sid, strict=True)


def test_inplace_terminal_turn_mutation_invalidates_hint_and_discovery(original_store):
    store, sid = original_store
    tid = _turn(store, sid, "hinted-client", "completed")
    first = store.turn_for_client(sid, "hinted-client")
    assert first is not None and first["status"] == "completed"

    path = store._turn_path(sid, tid)
    updated = dict(first)
    updated["status"] = "queued"
    updated["client_turn_id"] = "mutated-client"
    path.write_text(json.dumps(updated, separators=(",", ":")))

    assert store.turn_for_client(sid, "hinted-client") is None
    reloaded = store.turn_for_client(sid, "mutated-client")
    assert reloaded is not None and reloaded["status"] == "queued"

    path.write_text("{corrupt")
    assert store.turn_for_client(sid, "mutated-client") is None


def test_create_queued_turn_single_pass_and_closed_replay(original_store, monkeypatch):
    store, sid = original_store
    _turn(store, sid, "past-terminal", "completed")
    queued_turn, created = store.create_queued_turn(sid, client_turn_id="q-initial", message="First queued")
    assert created is True

    fresh_store = ChatSessionStore(store.root.parent, startup_maintenance=False)
    scan_calls = []
    orig_discovery = fresh_store._turn_discovery_rows

    def count_discovery(session_id, turns_dir, read):
        scan_calls.append(session_id)
        return orig_discovery(session_id, turns_dir, read)

    monkeypatch.setattr(fresh_store, "_turn_discovery_rows", count_discovery)

    # First enqueue of a new client_turn_id runs exactly ONE discovery pass (not two).
    second_turn, created_second = fresh_store.create_queued_turn(sid, client_turn_id="q-second", message="Second")
    assert created_second is True
    assert len(scan_calls) == 1

    # Replay of hinted q-second hits O(1) hint with zero directory scans.
    scan_calls.clear()
    replayed, created_replay = fresh_store.create_queued_turn(sid, client_turn_id="q-second", message="Second")
    assert created_replay is False
    assert replayed["turn_id"] == second_turn["turn_id"]
    assert scan_calls == []

    # Queue capacity limit still applies cleanly.
    for idx in range(18):
        _, ok = fresh_store.create_queued_turn(sid, client_turn_id=f"fill-{idx}", message=f"Fill {idx}")
        assert ok is True
    with pytest.raises(RuntimeError, match="session_queue_full"):
        fresh_store.create_queued_turn(sid, client_turn_id="overflow", message="Overflow")

    # Existing replay on closed session retains parity, while new enqueue raises KeyError.
    store.update_session(sid, status="closed", active_turn_id=None)
    replayed_closed, created_closed = fresh_store.create_queued_turn(sid, client_turn_id="q-initial", message="First queued")
    assert created_closed is False and replayed_closed["turn_id"] == queued_turn["turn_id"]
    with pytest.raises(KeyError, match="chat session was not found"):
        fresh_store.create_queued_turn(sid, client_turn_id="new-after-close", message="Nope")


def test_messages_reuses_paged_cache_and_preserves_strict_semantics(original_store, monkeypatch):
    import loopx.chat_store as chat_store_mod

    store, sid = original_store
    m1 = store.append_message(sid, role="user", text="Hello", turn_id="t1")
    first = store.messages(sid)
    assert [row["message_id"] for row in first] == [m1["message_id"]]

    # Mutating caller copy does not poison cache, and warm reads skip raw _read_jsonl.
    first[0]["text"] = "MutatedCopy"
    monkeypatch.setattr(chat_store_mod, "_read_jsonl", lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("unexpected _read_jsonl")))
    second = store.messages(sid)
    assert second[0]["text"] == "Hello"

    # Appending invalidates via byte digest automatically.
    m2 = store.append_message(sid, role="agent", text="World", turn_id="t1")
    third = store.messages(sid)
    assert [row["message_id"] for row in third] == [m1["message_id"], m2["message_id"]]

    # Restore _read_jsonl behavior cleanly when malformed tail exists.
    monkeypatch.undo()
    journal = store.sessions_root / sid / "messages.jsonl"
    with journal.open("a", encoding="utf-8") as handle:
        handle.write("{broken json line\n")
    tolerant = store.messages(sid, strict=False)
    assert [row["message_id"] for row in tolerant] == [m1["message_id"], m2["message_id"]]
    with pytest.raises(ValueError):
        store.messages(sid, strict=True)


def test_file_discovery_early_break_and_scalar_dict_isolation(tmp_path):
    discovery = FileChatDiscovery()
    p1, p2 = tmp_path / "one.json", tmp_path / "two.json"
    p1.write_text('{"id":"1","count":1,"flag":true,"none":null}')
    p2.write_text('{"id":"2","count":2,"flag":false,"none":null}')

    first_pass = list(discovery.rows(tmp_path, [p1, p2], read=lambda p: json.loads(p.read_text()), project=lambda _p, d: d))
    assert len(first_pass) == 2

    # Early break only visits p1; p2 must remain cached afterwards.
    for _path, view in discovery.rows(tmp_path, [p1, p2], read=lambda p: json.loads(p.read_text()), project=lambda _p, d: d):
        view["id"] = "mutated"
        break

    reads = []

    def tracking_read(p):
        reads.append(p)
        return json.loads(p.read_text())

    second_pass = list(discovery.rows(tmp_path, [p1, p2], read=tracking_read, project=lambda _p, d: d))
    assert reads == []
    assert second_pass[0][1]["id"] == "1"
    assert second_pass[1][1]["id"] == "2"


def test_strict_queue_does_not_reuse_header_probed_cache_for_corrupted_large_turn(original_store):
    store, sid = original_store
    t1 = store.accept_managed_turn(sid, client_turn_id="corrupt-large-turn", message="Hello").turn
    tid = t1["turn_id"]
    turn_path = store._turn_path(sid, tid)
    payload = json.loads(turn_path.read_text(encoding="utf-8"))
    payload["status"] = "completed"
    payload["attachments"] = [{"name": "big.txt", "data": "x" * 6000}]
    raw = json.dumps(payload)
    # Replace clean middle substring (well past the 1KB prefix) with unescaped quotes so JSON parsing fails
    # while keeping leading header and trailing '}' intact for the header probe.
    mid = len(raw) // 2
    corrupt = raw[:mid] + '", "bad": ]]]' + raw[mid + 12 :]
    assert len(corrupt.encode("utf-8")) > 4096 and corrupt.rstrip().endswith("}")
    turn_path.write_text(corrupt, encoding="utf-8")

    # Cold strict read fails on invalid JSON body.
    with pytest.raises(OSError, match="Queued Turn state is unreadable"):
        store.queued_turns(sid, strict=True)

    # Non-strict client lookup uses header probe without failing, populating _terminal_turn_discovery.
    assert store.turn_for_client(sid, "missing-client") is None

    # Subsequent strict read MUST still reject the corrupted middle body (isolated cache).
    with pytest.raises(OSError, match="Queued Turn state is unreadable"):
        store.queued_turns(sid, strict=True)
