from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from unittest.mock import patch

import pytest

from loopx.control_plane.collaboration import goal_instance_scope, inbox, peer_mailbox
from loopx.control_plane.effect_runtime import EffectRuntimeIOError
from loopx.control_plane.goals.source_session_registry_state import guard_path
from loopx.file_lock import try_exclusive_file_lock


def _write_registry(path: Path, instance_id: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "profile_id": "source_session_v1",
        "goals": [{"id": "g1", "repo": str(path.parent), "goal_instance_id": instance_id,
                   "coordination": {"registered_agents": ["worker"]}}],
    }), encoding="utf-8")


def test_retry_busy_recovers_and_exhausts(monkeypatch: pytest.MonkeyPatch) -> None:
    waits: list[float] = []
    monkeypatch.setattr(peer_mailbox, "sleep", waits.append)
    attempts = 0

    def flaky() -> str:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise peer_mailbox.PeerMailboxBusyError("io_busy")
        return "ok"

    assert peer_mailbox.retry_busy(flaky) == "ok" and attempts == 3 and len(waits) == 2
    with pytest.raises(peer_mailbox.PeerMailboxBusyError):
        peer_mailbox.retry_busy(lambda: (_ for _ in ()).throw(peer_mailbox.PeerMailboxBusyError("io_busy")))
    assert len(waits) == 6


def test_connection_maps_sqlite_busy_to_busy_error(tmp_path: Path) -> None:
    db_path = tmp_path / "peer-mailbox-v1" / "messages.sqlite3"
    db_path.parent.mkdir(parents=True)
    sqlite3.connect(db_path).close()
    err = sqlite3.OperationalError("database is locked")
    err.sqlite_errorcode, err.sqlite_errorname = sqlite3.SQLITE_BUSY, "SQLITE_BUSY"
    with patch.object(peer_mailbox.sqlite3, "connect", side_effect=err), pytest.raises(peer_mailbox.PeerMailboxBusyError, match="io_busy"):
        with peer_mailbox._connection(db_path):
            pass


def test_retry_mailbox_operation_releases_guard_and_checks_goal_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = tmp_path / "registry.json"
    _write_registry(registry, "ginst_" + "a" * 32)
    guard, free_during_sleep, calls = guard_path(registry, "g1"), [], 0

    def fake_sleep(_seconds: float) -> None:
        with try_exclusive_file_lock(guard) as held:
            free_during_sleep.append(held is not None)

    monkeypatch.setattr(peer_mailbox, "sleep", fake_sleep)

    def op(scope: goal_instance_scope.CollaborationGoalScope) -> str:
        nonlocal calls
        calls += 1
        with try_exclusive_file_lock(guard) as held:
            assert held is None
        if calls == 1:
            raise peer_mailbox.PeerMailboxBusyError("io_busy")
        return scope.current_goal_ref["goal_instance_id"]

    assert goal_instance_scope.retry_mailbox_operation(op, registry, goal_id="g1", agents=("worker",), caller_goal_ref=None) == "ginst_" + "a" * 32
    assert calls == 2 and free_during_sleep == [True]

    def drifting(_scope: goal_instance_scope.CollaborationGoalScope) -> str:
        _write_registry(registry, "ginst_" + "b" * 32)
        raise peer_mailbox.PeerMailboxBusyError("io_busy")

    with pytest.raises(ValueError, match="collaboration Goal changed"):
        goal_instance_scope.retry_mailbox_operation(drifting, registry, goal_id="g1", agents=("worker",), caller_goal_ref=None)


def test_read_inbox_transaction_maps_io_busy_only(tmp_path: Path) -> None:
    with patch("loopx.control_plane.effect_runtime.effect_runtime_result") as mocked:
        mocked.side_effect = EffectRuntimeIOError("busy", error_kind="io_error", diagnostic_code="io_busy", transient=True)
        with pytest.raises(peer_mailbox.PeerMailboxBusyError):
            inbox.read_inbox_transaction(tmp_path, {"operation": "pending"})
        mocked.side_effect = EffectRuntimeIOError("broken", error_kind="io_error", diagnostic_code="io_failure", transient=False)
        with pytest.raises(OSError) as exc_info:
            inbox.read_inbox_transaction(tmp_path, {"operation": "pending"})
        assert type(exc_info.value) is OSError
