"""End-to-end Python <-> Node 24 OAR Phase 4 storage tests (`sessions.sqlite`
WAL persistence, cold readback after daemon restart, and Dual-Read fallback for
legacy JSONL chat sessions).
"""
from __future__ import annotations

import os
import signal
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from loopx.chat_store import ChatSessionStore
from loopx.hosts.oar_client import OarHostError, OarSessionClient


def test_archive_retains_known_first_and_tail_failures_across_writer_crash(tmp_path: Path) -> None:
    db_path = tmp_path / "state" / "sessions.sqlite"
    writer = OarSessionClient(runtime_dir=tmp_path / "writer", sessions_db_path=db_path, allow_scripted_runtime=True)
    peer = OarSessionClient(runtime_dir=tmp_path / "peer", sessions_db_path=db_path, allow_scripted_runtime=True)
    killed = False
    try:
        writer.list_persisted_sessions()
        session = {"runtimeId": "scripted", "cwd": str(tmp_path), "scriptedTurns": [{"text": "ok"}] * 3}
        peer.open_session({**session, "sessionKey": "retained"})
        with closing(sqlite3.connect(db_path, isolation_level=None)) as db:
            db.executescript("""
                CREATE TRIGGER fail_first BEFORE INSERT ON oar_records WHEN NEW.session_key = 'gaps' AND NEW.seq = 0
                BEGIN SELECT RAISE(ABORT, 'record storage unavailable'); END;
                CREATE TRIGGER fail_health BEFORE UPDATE OF archive_health ON oar_sessions
                WHEN NEW.session_key = 'gaps' AND json_extract(NEW.archive_health, '$.degraded') = 1
                BEGIN SELECT RAISE(ABORT, 'metadata storage unavailable'); END;
            """)
            writer.open_session({**session, "sessionKey": "gaps"})
            writer.prompt({"session_key": "gaps", "input": "first"})
            assert writer.read_records("gaps")["persistence"]["failed_record_seqs"] == [0]
            assert peer.read_records("gaps")["persistence"]["degraded"] is None
            db.execute("DROP TRIGGER fail_health")
            writer.prompt({"session_key": "gaps", "input": "successful later records"})
            midway = peer.read_records("gaps")
            assert midway["status"] == "open"
            assert midway["persistence"]["failed_record_seqs"] == [0]
            db.executescript("""
                CREATE TRIGGER fail_tail BEFORE INSERT ON oar_records WHEN NEW.session_key = 'gaps'
                BEGIN SELECT RAISE(ABORT, 'tail storage unavailable'); END;
            """)
            writer.prompt({"session_key": "gaps", "input": "lost tail"})
            health = writer.read_records("gaps")["persistence"]
            failed = health["failed_record_seqs"]
            assert failed == [0, *range(midway["last_seq"] + 1, failed[-1] + 1)]
            assert health["failed_record_count"] == len(failed) > 1
        pid = int(writer.health()["pid"])
        assert peer.health()["pid"] != pid
        if os.name == "nt":
            writer.terminate_contained_processes()
        else:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
        killed = True
        cold = peer.read_records("gaps")
        assert cold["status"] == "closed"
        assert cold["last_seq"] == midway["last_seq"]
        assert cold["persistence"] == health
        assert peer.read_persisted_session("gaps")["persistence"] == health
        assert [s["session_key"] for s in peer.list_persisted_sessions(status="open")["sessions"]] == ["retained"]
        assert peer.prompt({"session_key": "retained", "input": "after crash"})["text"] == "ok"
    finally:
        if not killed:
            writer.shutdown()
        writer.close_transport()
        peer.shutdown()


def test_oar_client_persists_records_across_daemon_restart_and_dual_reads_legacy(
    tmp_path: Path,
) -> None:
    runtime_dir = tmp_path / "oar-host"
    sessions_db = tmp_path / "state" / "sessions.sqlite"
    chat = ChatSessionStore(tmp_path / "legacy-runtime")
    legacy_dir = chat.sessions_root
    session_id = "legacy-chat-001"
    chat.create_session(
        session_id=session_id,
        goal_id="storage-test",
        agent_id="codex",
        adapter_kind="codex",
        upstream_thread_id="thr_legacy_abc",
        agent_model_id="gpt-5.4",
    )
    legacy_message = chat.append_message(session_id, role="user", text="legacy hello")

    client1 = OarSessionClient(
        runtime_dir=runtime_dir,
        idle_ms=30_000,
        allow_scripted_runtime=True,
        sessions_db_path=sessions_db,
        legacy_chat_sessions_dir=legacy_dir,
    )
    try:
        health = client1.health()
        assert health["sessions_db_path"] == str(sessions_db.resolve())
        pid1 = health["pid"]

        opened = client1.open_session(
            {
                "sessionKey": "persist-py-1",
                "runtimeId": "scripted",
                "cwd": str(tmp_path),
                "permissionMode": "read_only",
                "scriptedTurns": [{"text": "stored in sqlite"}],
            }
        )
        assert opened["session_key"] == "persist-py-1"

        prompted = client1.prompt(
            {
                "session_key": "persist-py-1",
                "input": "hello persistent daemon",
            }
        )
        assert prompted["kind"] == "ended"
        assert isinstance(prompted["outcome"], dict)
        assert prompted["outcome"]["kind"] == "completed"
        assert prompted["text"] == "stored in sqlite"
        live = client1.read_records("persist-py-1", include_view=True, include_tasks=True)
        conversation = live["conversation"]
        assert isinstance(conversation, dict)
        inputs = [message["input"] for message in conversation["inputs"].values()]
        assert inputs == ["hello persistent daemon"]
        assert conversation["cursors"] == {opened["native_session_id"]: live["last_seq"]}
        assert isinstance(live["tasks"], dict) and live["tasks"]["exitErrors"] == []
        client1.close_session("persist-py-1")
    finally:
        client1.shutdown()

    assert sessions_db.is_file()

    # Start a brand-new daemon pointing at the same sessions.sqlite + legacy dir.
    client2 = OarSessionClient(
        runtime_dir=runtime_dir,
        idle_ms=30_000,
        allow_scripted_runtime=True,
        sessions_db_path=sessions_db,
        legacy_chat_sessions_dir=legacy_dir,
    )
    try:
        health2 = client2.health()
        assert health2["pid"] != pid1

        listed = client2.list_persisted_sessions(status="closed")
        assert listed["store_enabled"] is True
        assert listed["count"] == 1
        sessions = listed["sessions"]
        assert isinstance(sessions, list)
        assert sessions[0]["session_key"] == "persist-py-1"

        # Cold readback through standard `read_records` falls back to sessions.sqlite.
        cold = client2.read_records("persist-py-1", include_view=True, include_tasks=True)
        assert cold["source"] == "sqlite"
        assert cold["status"] == "closed"
        assert isinstance(cold["records"], list) and len(cold["records"]) > 0
        assert isinstance(cold["conversation"], dict)
        assert cold["conversation"]["inputs"] == conversation["inputs"]
        assert cold["conversation"]["cursors"] == {opened["native_session_id"]: cold["last_seq"]}
        assert isinstance(cold["tasks"], dict) and cold["tasks"]["exitErrors"] == []

        # Persisted session readback from SQLite.
        persisted = client2.read_persisted_session("persist-py-1")
        assert persisted["source"] == "sqlite"
        assert persisted["session_key"] == "persist-py-1"
        assert isinstance(persisted["records"], list) and len(persisted["records"]) > 0

        # Dual-Read fallback for legacy JSONL conversation.
        legacy = client2.read_persisted_session("legacy-chat-001")
        assert legacy["source"] == "legacy_jsonl"
        assert legacy["resumable_thread_id"] == "thr_legacy_abc"
        assert legacy["legacy_messages"] == [legacy_message]

        resume = {
            "sessionKey": session_id, "runtimeId": "scripted", "cwd": str(tmp_path),
            "permissionMode": "read_only", "scriptedTurns": [{"text": "continued"}],
        }
        with pytest.raises(OarHostError) as collision:
            client2.open_session({**resume, "resume": "unrelated-thread"})
        assert collision.value.code == "oar_session_exists"
        assert client2.read_persisted_session(session_id) == legacy

        client2.open_session({**resume, "resume": "thr_legacy_abc"})
        assert client2.prompt({"session_key": session_id, "input": "continue"})["text"] == "continued"
        client2.close_session(session_id)
        migrated = client2.read_persisted_session(session_id)
        assert migrated["source"] == "sqlite"
        assert migrated["resumable_thread_id"] == "thr_legacy_abc"
        assert migrated["legacy_messages"] == [legacy_message]
        assert migrated["records"]
    finally:
        client2.shutdown()


def test_large_legacy_transcript_pages_before_and_after_resume(tmp_path: Path) -> None:
    chat = ChatSessionStore(tmp_path / "chat")
    key = "long-chat"
    chat.create_session(session_id=key, goal_id="history", agent_id="codex",
                        adapter_kind="codex", upstream_thread_id="old-thread")
    ids = []
    for n in range(1025):
        message = chat.append_message(key, role="user", text=f"{n}\n" + "界" * 5500)
        ids.append(message["message_id"])
    client = OarSessionClient(runtime_dir=tmp_path / "host", sessions_db_path=tmp_path / "db" / "sessions.sqlite",
                              allow_scripted_runtime=True, legacy_chat_sessions_dir=chat.sessions_root)
    try:
        for migrated in (False, True):
            if migrated:
                client.open_session({"sessionKey": key, "runtimeId": "scripted", "resume": "old-thread",
                                     "cwd": str(tmp_path), "permissionMode": "read_only", "scriptedTurns": [{"text": "new answer"}]})
                client.prompt({"sessionKey": key, "input": "continue"})
                client.close_session(key)
            page = client.read_persisted_session(key, limit=1)
            assert page["source"] == ("sqlite" if migrated else "legacy_jsonl")
            assert bool(page["records"]) == migrated
            assert len(page["legacy_messages"]) == 1
            received = [page["legacy_messages"][0]["message_id"]]
            offset = page["next_legacy_offset"]
            assert isinstance(offset, int) and offset > 0
            with pytest.raises(OarHostError) as invalid:
                client.read_persisted_session(key, legacy_offset=offset - 1)
            assert invalid.value.code == "invalid_request"
            while offset is not None:
                page = client.read_persisted_session(key, legacy_offset=offset)
                assert not page["records"]
                received.extend(row["message_id"] for row in page["legacy_messages"])
                next_offset = page["next_legacy_offset"]
                assert next_offset is None or next_offset > offset
                offset = next_offset
            assert received == ids
        transcript = chat.sessions_root / key / "messages.jsonl"
        row_offset = transcript.stat().st_size
        large = chat.append_message(key, role="agent", text="x" * (9 * 1024 * 1024))
        # A whole individual message may exceed the normal page budget and still fit the public response.
        final_size = transcript.stat().st_size
        assert client.read_persisted_session(key, legacy_offset=row_offset)["legacy_messages"] == [large]
        chat.append_message(key, role="agent", text="x" * (16 * 1024 * 1024))
        with pytest.raises(OarHostError) as oversized:
            client.read_persisted_session(key, legacy_offset=final_size)
        assert oversized.value.code == "oar_legacy_message_too_large"
    finally:
        client.shutdown()
