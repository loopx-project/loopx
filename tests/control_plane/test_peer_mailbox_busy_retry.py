from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from threading import Event, Thread
from unittest.mock import patch

import pytest

from loopx.capabilities.manager_context import _root
from loopx.control_plane.collaboration import goal_instance_scope, inbox, peer_mailbox, peers
from loopx.control_plane.effect_runtime import EffectRuntimeIOError
from loopx.control_plane.goals.source_session_registry_state import guard_path
from loopx.file_lock import LockAcquireTimeoutError, try_exclusive_file_lock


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


def test_peer_request_keeps_normal_wait_outside_retry_scope(tmp_path: Path) -> None:
    registry = tmp_path / "registry.json"
    registry.write_text(json.dumps({"goals": [{
        "id": "delivery", "repo": str(tmp_path),
        "coordination": {"registered_agents": ["sender", "receiver"]},
    }]}), encoding="utf-8")
    runtime = tmp_path / "runtime"
    brief = {"schema_version": "collaboration_brief_v0", "purpose": "Review an artifact",
             "context": "Check its contents", "constraints": [], "inputs": [],
             "acceptance": ["Check the artifact"], "return_requirement": "Return findings"}
    request_args = (runtime, registry, "delivery", "sender", "receiver")
    peers.request(*request_args, "seed", brief)
    database = _root(runtime) / peer_mailbox.DATABASE
    locked = Event()
    release = Event()

    def hold_writer() -> None:
        with closing(sqlite3.connect(database)) as writer:
            writer.execute("BEGIN IMMEDIATE")
            locked.set()
            release.wait(0.65)
            writer.rollback()

    thread = Thread(target=hold_writer)
    thread.start()
    try:
        assert locked.wait(3)
        result = peers.request(*request_args, "under-contention", brief)
        assert result["status"] == "delivered"
    finally:
        release.set()
        thread.join()


def test_retry_mailbox_operation_retries_lock_timeout_only_before_operation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    registry = tmp_path / "registry.json"
    _write_registry(registry, "ginst_" + "c" * 32)
    waits: list[float] = []
    seen_timeouts: list[float | None] = []
    monkeypatch.setattr(goal_instance_scope, "_sleep", waits.append)

    real_scope = goal_instance_scope.collaboration_goal_scope
    scope_attempts = 0

    def flaky_scope(*args, **kwargs):
        nonlocal scope_attempts
        scope_attempts += 1
        seen_timeouts.append(kwargs.get("timeout_seconds"))
        if scope_attempts < 3:
            raise LockAcquireTimeoutError(incident={}, incident_recorded=False, incident_channel="none")
        return real_scope(*args, **kwargs)

    monkeypatch.setattr(goal_instance_scope, "collaboration_goal_scope", flaky_scope)
    op_calls = 0

    def op(scope: goal_instance_scope.CollaborationGoalScope) -> str:
        nonlocal op_calls
        op_calls += 1
        return scope.current_goal_ref["goal_instance_id"]

    assert (
        goal_instance_scope.retry_mailbox_operation(
            op, registry, goal_id="g1", agents=("worker",), caller_goal_ref=None,
        )
        == "ginst_" + "c" * 32
    )
    assert scope_attempts == 3 and op_calls == 1 and len(waits) == 2
    assert all(timeout == goal_instance_scope._MAILBOX_LOCK_TIMEOUT_SECONDS for timeout in seen_timeouts)

    # LockAcquireTimeoutError raised inside operation() itself must NOT be blindly retried.
    monkeypatch.setattr(goal_instance_scope, "collaboration_goal_scope", real_scope)
    inner_calls = 0

    def inner_timeout(_scope: goal_instance_scope.CollaborationGoalScope) -> str:
        nonlocal inner_calls
        inner_calls += 1
        raise LockAcquireTimeoutError(incident={}, incident_recorded=False, incident_channel="none")

    with pytest.raises(LockAcquireTimeoutError):
        goal_instance_scope.retry_mailbox_operation(
            inner_timeout, registry, goal_id="g1", agents=("worker",), caller_goal_ref=None,
        )
    assert inner_calls == 1
