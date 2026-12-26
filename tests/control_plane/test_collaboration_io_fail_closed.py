"""Adversarial fail-closed I/O tests for Python collaboration modules."""

from __future__ import annotations

import errno
import hashlib
import json
import os
from pathlib import Path
import plistlib
import stat
import pytest

from loopx.control_plane.collaboration import (
    action_store,
    inbox,
    managed_peer_sessions,
    operation_wake,
    peer_host_route,
    peer_mailbox,
    source_chat_observation,
)
from loopx.control_plane.collaboration.collaboration_regular_file_io import (
    assert_regular_write_target,
    read_regular_file_bytes,
    read_regular_file_text,
    reject_symlink_components,
)


def _req_id(label: str) -> str:
    return hashlib.sha256(label.encode("utf-8")).hexdigest()


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink/FIFO semantics")
def test_regular_file_io_rejects_symlinks_hardlinks_fifos_and_oversized(tmp_path: Path) -> None:
    anchor = tmp_path / "runtime"
    anchor.mkdir()
    real_file = anchor / "data.json"
    real_file.write_text('{"ok": true}', encoding="utf-8")

    # Valid regular single-link file works
    assert read_regular_file_text(real_file, max_bytes=64, anchor=anchor) == '{"ok": true}'

    # Oversized rejected
    with pytest.raises(ValueError, match="exceeds maximum size"):
        read_regular_file_bytes(real_file, max_bytes=4, anchor=anchor)

    # Live symlink rejected
    outside = tmp_path / "outside.json"
    outside.write_text('{"secret": 1}', encoding="utf-8")
    live_link = anchor / "live.json"
    live_link.symlink_to(outside)
    with pytest.raises(OSError) as exc_live:
        read_regular_file_text(live_link, max_bytes=64, anchor=anchor)
    assert exc_live.value.errno == errno.ELOOP

    # Dangling symlink rejected on both read and write target checks
    dangling = anchor / "dangling.json"
    dangling.symlink_to(tmp_path / "missing-target.json")
    with pytest.raises(OSError) as exc_dangling:
        read_regular_file_text(dangling, max_bytes=64, anchor=anchor)
    assert exc_dangling.value.errno == errno.ELOOP
    with pytest.raises(OSError) as exc_write_dangling:
        assert_regular_write_target(dangling, anchor=anchor)
    assert exc_write_dangling.value.errno == errno.ELOOP

    # Hard link rejected on both read and write target checks
    hard = anchor / "hard.json"
    os.link(outside, hard)
    with pytest.raises(OSError) as exc_hard:
        read_regular_file_text(hard, max_bytes=64, anchor=anchor)
    assert exc_hard.value.errno == errno.EMLINK
    with pytest.raises(OSError) as exc_write_hard:
        assert_regular_write_target(hard, anchor=anchor)
    assert exc_write_hard.value.errno == errno.EMLINK

    # FIFO fails closed without blocking
    fifo = anchor / "pipe.json"
    os.mkfifo(fifo)
    with pytest.raises(OSError):
        read_regular_file_text(fifo, max_bytes=64, anchor=anchor)

    # Symlinked intermediate directory under anchor rejected
    real_dir = tmp_path / "external_dir"
    real_dir.mkdir()
    (real_dir / "nested.json").write_text("{}", encoding="utf-8")
    linked_dir = anchor / "subdir"
    linked_dir.symlink_to(real_dir)
    with pytest.raises(OSError) as exc_dir:
        reject_symlink_components(linked_dir / "nested.json", anchor=anchor)
    assert exc_dir.value.errno == errno.ELOOP


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink/hardlink semantics")
def test_inbox_file_io_fail_closed(tmp_path: Path) -> None:
    runtime = tmp_path / "runtime"
    mc_root = runtime / ".local" / "manager-context"
    req_id = _req_id("inbox-req-1")
    decisions_dir = mc_root / "decisions"
    replies_dir = mc_root / "replies" / req_id
    decisions_dir.mkdir(parents=True)
    replies_dir.mkdir(parents=True)

    outside = tmp_path / "outside.json"
    outside.write_text(json.dumps({"decision": "adopt"}), encoding="utf-8")

    # _read_file rejects live symlink, hard link, oversized, and symlinked subdir
    sym_record = decisions_dir / f"{req_id}.json"
    sym_record.symlink_to(outside)
    with pytest.raises(OSError):
        inbox._read_file(sym_record)

    # _receipt reports unreadable on dangling symlink (previously returned empty/{}, None)
    sym_record.unlink()
    sym_record.symlink_to(tmp_path / "dangling-decision.json")
    row = {"request_id": req_id, "goal_id": "g1", "agent_id": "a1"}
    val, err = inbox._receipt(runtime, "decisions", row, include_peer=False)
    assert val == {}
    assert err == "decisions_unreadable_or_conflicting"

    # _write_file refuses to clobber dangling symlink or hard link
    with pytest.raises(OSError):
        inbox._write_file(sym_record, {"decision": "adopt"})
    sym_record.unlink()
    os.link(outside, sym_record)
    with pytest.raises(OSError):
        inbox._write_file(sym_record, {"decision": "adopt"})
    with pytest.raises(OSError):
        inbox._read_file(sym_record)

    # Oversized record fails closed with exact error message
    big_record = decisions_dir / f"{_req_id('big')}.json"
    big_record.write_text('{"x":"' + ("a" * 128_050) + '"}', encoding="utf-8")
    with pytest.raises(ValueError, match="manager context record too large"):
        inbox._read_file(big_record)

    # reply_status reports explicit_unverified on dangling symlink .delivery.json
    reply_file = replies_dir / "conclusion.json"
    reply_file.write_text(json.dumps({"phase": "conclusion", "text": "done", "created_at": "2026-12-26T00:00:00Z"}), encoding="utf-8")
    delivery_file = replies_dir / "conclusion.delivery.json"
    delivery_file.symlink_to(tmp_path / "nonexistent-delivery.json")
    statuses = inbox.reply_status(runtime, row, include_peer=False)
    assert len(statuses) == 1
    assert statuses[0]["status"] == "explicit_unverified"
    assert statuses[0]["error"] == "delivery_state_unreadable"

    # result_paths fails closed on symlinked replies folder
    other_dir = tmp_path / "other_replies"
    other_dir.mkdir()
    linked_replies = mc_root / "replies" / _req_id("linked-folder")
    linked_replies.symlink_to(other_dir)
    with pytest.raises(OSError):
        inbox.result_paths(linked_replies, include_peer=False)


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink/hardlink semantics")
def test_peer_mailbox_fail_closed_on_symlinks_hardlinks_and_sidecars(tmp_path: Path) -> None:
    runtime = tmp_path / "runtime"
    mc_root = runtime / ".local" / "manager-context"
    req_id = _req_id("peer-req-1")
    op_id = _req_id("peer-op-1")
    sender_scope = _req_id("sender")
    receiver_scope = _req_id("receiver")
    op_path = mc_root / "peer-operations" / sender_scope / f"{op_id}.json"
    entry_path = mc_root / "entries" / receiver_scope / f"{req_id}.json"

    record = {
        "request_id": req_id,
        "goal_id": "g1",
        "agent_id": "a2",
        "source_agent_id": "a1",
        "source_kind": "peer",
        "brief": "check",
    }
    entry = {**record, "delivered_at": "2026-12-26T00:00:00Z"}

    # Normal publish & readback works and tightens mode to 0o600
    peer_mailbox.publish(op_path, record, receiver_scope, entry)
    assert peer_mailbox.receiver_entry(entry_path) == entry
    db_path = mc_root / "peer-mailbox-v1" / "messages.sqlite3"
    assert stat.S_IMODE(db_path.stat().st_mode) == 0o600

    # Hard-linked SQLite database fails closed
    db_alias = tmp_path / "db-hardlink.sqlite3"
    os.link(db_path, db_alias)
    with pytest.raises(OSError) as exc_hard_db:
        peer_mailbox.receiver_entry(entry_path)
    assert exc_hard_db.value.errno == errno.EMLINK
    db_alias.unlink()

    # Symlinked SQLite sidecar (-wal) fails closed
    outside_wal = tmp_path / "outside.wal"
    outside_wal.write_bytes(b"")
    wal_path = Path(f"{db_path}-wal")
    wal_path.symlink_to(outside_wal)
    with pytest.raises(OSError) as exc_wal_sym:
        peer_mailbox.receiver_entry(entry_path)
    assert exc_wal_sym.value.errno == errno.ELOOP
    wal_path.unlink()

    # Hard-linked SQLite sidecar (-journal) fails closed
    journal_src = tmp_path / "outside.journal"
    journal_src.write_bytes(b"")
    journal_path = Path(f"{db_path}-journal")
    os.link(journal_src, journal_path)
    with pytest.raises(OSError) as exc_j_hard:
        peer_mailbox.receiver_entry(entry_path)
    assert exc_j_hard.value.errno == errno.EMLINK
    journal_path.unlink()

    # Symlinked provisioned marker fails closed
    marker = mc_root / "peer-mailbox-v1.initialized"
    marker.unlink()
    marker.symlink_to(tmp_path / "dangling-marker")
    with pytest.raises(OSError) as exc_marker:
        peer_mailbox.receiver_entry(entry_path)
    assert exc_marker.value.errno == errno.ELOOP
    marker.unlink()
    marker.write_text("SQLite peer mailbox initialized\n", encoding="utf-8")

    # Symlinked peer-mailbox-v1 directory fails closed
    runtime2 = tmp_path / "runtime2"
    mc2 = runtime2 / ".local" / "manager-context"
    mc2.mkdir(parents=True)
    real_mailbox_dir = tmp_path / "external_mailbox"
    real_mailbox_dir.mkdir()
    (mc2 / "peer-mailbox-v1").symlink_to(real_mailbox_dir)
    with pytest.raises(OSError) as exc_dir:
        peer_mailbox.matching_request_ids(mc2, [req_id])
    assert exc_dir.value.errno == errno.ELOOP


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink/hardlink semantics")
def test_action_store_fail_closed_without_mutating_symlink_targets(tmp_path: Path) -> None:
    runtime = tmp_path / "runtime"
    actions_dir = runtime / "chat" / "actions"
    actions_dir.mkdir(parents=True)

    outside = tmp_path / "outside-actions.json"
    outside.write_text('{"schema_version": "loopx_chat_action_store_v1", "proposals": {}, "idempotency": {}}', encoding="utf-8")
    os.chmod(outside, 0o644)

    # Live symlink at actions.json must fail closed and NOT chmod outside target
    store_file = actions_dir / "actions.json"
    store_file.symlink_to(outside)
    with pytest.raises(OSError):
        action_store.ChatActionStore(actions_dir)
    assert stat.S_IMODE(outside.stat().st_mode) == 0o644
    with pytest.raises(ValueError, match="unavailable"):
        action_store.read_action_proposals(runtime, goal_id="g1")

    # Hard-linked actions.json must fail closed
    store_file.unlink()
    os.link(outside, store_file)
    with pytest.raises(OSError):
        action_store.ChatActionStore(actions_dir)
    with pytest.raises(ValueError, match="unavailable"):
        action_store.read_action_proposals(runtime, goal_id="g1")

    # Normal store works; swapping actions.json to symlink fails closed on _read and _write
    store_file.unlink()
    store = action_store.ChatActionStore(actions_dir)
    assert action_store.read_action_proposals(runtime, goal_id="g1") == []
    store_file.unlink()
    store_file.symlink_to(outside)
    with pytest.raises(ValueError, match="unreadable"):
        store._read()
    with pytest.raises(OSError):
        store._write(store._empty_payload())

    # Symlinked actions directory rejected at __init__
    runtime2 = tmp_path / "runtime2"
    (runtime2 / "chat").mkdir(parents=True)
    ext_dir = tmp_path / "ext_actions"
    ext_dir.mkdir()
    (runtime2 / "chat" / "actions").symlink_to(ext_dir)
    with pytest.raises(OSError):
        action_store.ChatActionStore.for_runtime(runtime2)


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlink/hardlink semantics")
def test_managed_peer_sessions_peer_host_route_operation_wake_and_source_chat_fail_closed(tmp_path: Path) -> None:
    # 1. managed_peer_sessions: symlinked/hard-linked session.json -> marked corrupt, absent -> skipped
    runtime = tmp_path / "runtime"
    sessions_dir = runtime / "chat" / "sessions"
    (sessions_dir / "sess-absent").mkdir(parents=True)
    (sessions_dir / "sess-symlink").mkdir(parents=True)
    (sessions_dir / "sess-hardlink").mkdir(parents=True)
    outside_meta = tmp_path / "outside-session.json"
    outside_meta.write_text(json.dumps({"session_id": "sess-hardlink"}), encoding="utf-8")
    (sessions_dir / "sess-symlink" / "session.json").symlink_to(outside_meta)
    os.link(outside_meta, sessions_dir / "sess-hardlink" / "session.json")

    rows, corrupt = managed_peer_sessions._scan_session_metadata([runtime])
    assert rows == []
    assert "sess-absent" not in corrupt
    assert "sess-symlink" in corrupt
    assert "sess-hardlink" in corrupt

    # 2. managed_peer_sessions: hard-linked LaunchAgent plist rejected
    fake_home = tmp_path / "home"
    la_dir = fake_home / "Library" / "LaunchAgents"
    la_dir.mkdir(parents=True)
    plist_src = tmp_path / "outside.plist"
    reg_file = tmp_path / "registry.json"
    reg_file.write_text(json.dumps({"goals": []}), encoding="utf-8")
    plist_src.write_bytes(plistlib.dumps({"ProgramArguments": ["loopx", "chat", "--registry", str(reg_file)]}))
    os.link(plist_src, la_dir / "com.loopx.chat.plist")
    assert managed_peer_sessions._service_chat_runtime_root_for_registry(reg_file, user_home=fake_home) is None

    # 3. peer_host_route: symlinked & hard-linked registry rejected
    sym_reg = tmp_path / "sym-registry.json"
    sym_reg.symlink_to(reg_file)
    with pytest.raises(OSError):
        peer_host_route._read_route_registry(sym_reg)
    hard_reg = tmp_path / "hard-registry.json"
    os.link(reg_file, hard_reg)
    with pytest.raises(OSError):
        peer_host_route._read_route_registry(hard_reg)
    hard_reg.unlink()

    # 4. operation_wake: symlinked execution_config fails closed cleanly
    project = tmp_path / "project"
    project.mkdir()
    outside_cfg = tmp_path / "outside-delegation.json"
    outside_cfg.write_text(json.dumps({"schema_version": "loopx_local_delegation_v0", "bindings": []}), encoding="utf-8")
    cfg_link = project / "delegation.json"
    cfg_link.symlink_to(outside_cfg)
    result = operation_wake.dispatch_confirmed_operation_wake(
        {"normalized_parameters": {"goal_id": "g1"}},
        runtime_root=runtime,
        configuration={
            "goal_id": "g1",
            "project": str(project),
            "execution_config": str(cfg_link),
            "binding_id": "b1",
            "registry_path": str(reg_file),
            "requester_agent_id": "a1",
        },
    )
    assert result["execution_allowed"] is False
    assert result["native_start_verified"] is False

    # 5. source_chat_observation: symlinked turns dir and hard-linked session.json fail closed
    chat_root = tmp_path / "chat_root"
    sdir = chat_root / "chat" / "sessions" / "sess1"
    sdir.mkdir(parents=True)
    ext_turns = tmp_path / "ext_turns"
    ext_turns.mkdir()
    (sdir / "turns").symlink_to(ext_turns)
    (sdir / "session.json").write_text(
        json.dumps({
            "schema_version": source_chat_observation.CHAT_SESSION_SCHEMA_VERSION,
            "session_id": "sess1",
            "channel_id": "ch1",
            "status": "open",
        }),
        encoding="utf-8",
    )
    route = {
        "source_chat_runtime_root": str(chat_root),
        "session_id": "sess1",
        "client_turn_id": "turn1",
        "channel_id": "ch1",
    }
    with pytest.raises(ValueError, match="original source conversation unavailable"):
        source_chat_observation.observe_source_chat(chat_root, route)
