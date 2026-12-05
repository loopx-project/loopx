"""End-to-end Python <-> Node 24 OAR Phase 4 storage tests (`sessions.sqlite`
WAL persistence, cold readback after daemon restart, and Dual-Read fallback for
legacy JSONL chat sessions).
"""
from __future__ import annotations

from pathlib import Path

import pytest

from loopx.chat_store import ChatSessionStore
from loopx.hosts.oar_client import OarHostError, OarSessionClient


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
