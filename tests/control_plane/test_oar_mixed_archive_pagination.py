"""Read a legacy conversation whose resumed native event stream exceeds one RPC frame."""
import json
import sqlite3
from pathlib import Path

import pytest

from loopx.chat.store import ChatSessionStore
from loopx.hosts.oar_client import OarHostError, OarSessionClient


def test_degraded_archive_pages_native_records_with_its_failure_metadata(tmp_path: Path) -> None:
    db = tmp_path / "state" / "sessions.sqlite"
    client = OarSessionClient(runtime_dir=tmp_path / "host", sessions_db_path=db, allow_scripted_runtime=True)
    try:
        key = "partial"
        opened = client.open_session({"sessionKey": key, "runtimeId": "scripted", "cwd": str(tmp_path)})
        client.close_session(key)
        native = opened["native_session_id"]
        missing = list(range(1000))
        health = {"degraded": True, "failedRecordCount": len(missing), "failedRecordSeqs": missing,
                  "lastError": "storage unavailable"}
        with sqlite3.connect(db) as saved:
            saved.execute("DELETE FROM oar_records WHERE session_key = ?", (key,))
            saved.execute("UPDATE oar_sessions SET archive_health = ? WHERE session_key = ?", (json.dumps(health), key))
            for seq in (1000, 1001):
                event = {"seq": seq, "sessionId": native, "agentPath": [], "kind": "frame",
                         "body": {"native": {"text": "x" * (8 * 1024 * 1024 - 1024)}, "events": []}}
                saved.execute(
                    "INSERT INTO oar_records (session_key, seq, native_session_id, kind, record_json, recorded_at_ms) "
                    "VALUES (?, ?, ?, 'frame', ?, 0)",
                    (key, seq, native, json.dumps(event, separators=(",", ":"))))
        page = client.read_persisted_session(key)
        assert [row["seq"] for row in page["records"]] == [1000]
        assert page["next_after_seq"] == 1000
        assert page["persistence"]["failed_record_seqs"] == missing
        tail = client.read_persisted_session(key, after_seq=page["next_after_seq"])
        assert [row["seq"] for row in tail["records"]] == [1001]
        assert tail["next_after_seq"] is None
        assert tail["persistence"] == page["persistence"]
    finally:
        client.shutdown()


def test_imported_archive_pages_both_histories_independently(tmp_path: Path) -> None:
    chat = ChatSessionStore(tmp_path / "chat")
    key = "imported"
    chat.create_session(session_id=key, goal_id="history", agent_id="codex",
                        adapter_kind="codex", upstream_thread_id="native")
    transcript = chat.sessions_root / key / "messages.jsonl"
    transcript.write_text('\ufeff{"text":"first"}\n{"text":"second"}', encoding="utf-8")
    db = tmp_path / "state" / "sessions.sqlite"
    client = OarSessionClient(runtime_dir=tmp_path / "host", sessions_db_path=db,
                              legacy_chat_sessions_dir=chat.sessions_root, allow_scripted_runtime=True)

    def check_record_pages(source: str) -> None:
        with sqlite3.connect(db) as saved:
            persisted = iter(saved.execute("SELECT record_json FROM oar_records WHERE session_key = ? ORDER BY seq", (key,)))
            page = client.read_records(key)
            assert page["source"] == source and page["next_after_seq"] is not None
            last_seq = page["last_seq"]
            while True:
                assert page["last_seq"] == last_seq
                for record in page["records"]:
                    assert record == json.loads(next(persisted)[0])
                cursor = page["next_after_seq"]
                if cursor is None:
                    break
                assert cursor == page["records"][-1]["seq"]
                page = client.read_records(key, after_seq=cursor)
            assert next(persisted, None) is None
        with pytest.raises(OarHostError) as oversized:
            client.read_records(key, limit=1, include_conversation=True)
        assert oversized.value.code == "response_too_large"
        assert oversized.value.failure_kind != "transport_lost"

    try:
        client.open_session({"sessionKey": key, "runtimeId": "scripted", "resume": "native",
                             "cwd": str(tmp_path), "permissionMode": "read_only",
                             "scriptedTurns": [{"text": "reply"}] * 17})
        for index in range(17):
            client.prompt({"session_key": key, "input": f"{index} " + "x" * (1024 * 1024)})
            if index == 5:
                with_projection = client.read_records(key, include_conversation=True)
                assert with_projection["next_after_seq"] < with_projection["last_seq"]
                assert [m["input"] for m in with_projection["conversation"]["inputs"].values()] == [
                    f"{i} " + "x" * (1024 * 1024) for i in range(6)
                ]
        check_record_pages("live")
        client.close_session(key)
        first_pid = client.health()["pid"]
        client.shutdown()
        client = OarSessionClient(runtime_dir=tmp_path / "host", sessions_db_path=db,
                                  legacy_chat_sessions_dir=chat.sessions_root, allow_scripted_runtime=True)
        assert client.health()["pid"] != first_pid
        check_record_pages("sqlite")

        first = client.read_persisted_session(key, limit=1)
        assert first["legacy_messages"] == [{"text": "first"}]
        assert first["next_legacy_offset"] is not None
        legacy = client.read_persisted_session(key, legacy_offset=first["next_legacy_offset"])
        assert legacy["legacy_messages"] == [{"text": "second"}]
        assert legacy["records"] == [] and legacy["next_legacy_offset"] is None

        # All records fit the requested row count, but their bytes exceed the RPC frame.
        with sqlite3.connect(db) as saved:
            bounds = saved.execute(
                "SELECT count(*), sum(length(CAST(record_json AS BLOB))) FROM oar_records WHERE session_key = ?", (key,)
            ).fetchone()
            assert bounds[0] < 2_000 and bounds[1] > 16 * 1024 * 1024
            persisted = iter(saved.execute(
                "SELECT record_json FROM oar_records WHERE session_key = ? ORDER BY seq", (key,)
            ))
            native = client.read_persisted_session(key, limit=2_000)
            assert native["next_after_seq"] is not None
            while True:
                for record in native["records"]:
                    assert record == json.loads(next(persisted)[0])
                cursor = native["next_after_seq"]
                if cursor is None:
                    break
                assert cursor == native["records"][-1]["seq"]
                native = client.read_persisted_session(key, after_seq=cursor, limit=2_000)
                assert native["legacy_messages"] == [] and native["next_legacy_offset"] is None
            assert next(persisted, None) is None

        # An unreadable legacy row must not prevent readback of the native records.
        with transcript.open("wb") as out:
            out.write(b'{"text":"')
            for _ in range(16):
                out.write(b"x" * (1024 * 1024))
            out.write(b'"}\n')
        partial = client.read_persisted_session(key, limit=1)
        assert partial["records"] and partial["legacy_messages"] == []
        assert partial["next_legacy_offset"] == 0
        with pytest.raises(OarHostError) as oversized:
            client.read_persisted_session(key, legacy_offset=0)
        assert oversized.value.code == "oar_legacy_message_too_large"
    finally:
        client.shutdown()
