"""Contract and real-IO parity tests for `epoch_prefetch_io` extraction."""
from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import sqlite3
import sys
from unittest.mock import Mock

import pytest

from loopx.canary.maintainability_ratchet import (
    module_metrics,
    resolved_imports,
)
from loopx.control_plane.turn_driver import epoch_prefetch, epoch_prefetch_io
from loopx.control_plane.turn_driver.epoch_prefetch_io import (
    EPOCH_PREFETCH_SCHEMA_VERSION,
    _record_identity_key,
    _utf8_prefix,
    lookup_or_heal_epoch_prefetch_record,
    persist_epoch_prefetch_record,
    run_bounded_prefetch_subprocess,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
PACKAGE_ROOT = REPO_ROOT / "loopx"
EPOCH_PREFETCH_IO_PATH = PACKAGE_ROOT / "control_plane" / "turn_driver" / "epoch_prefetch_io.py"

MOVED_SYMBOLS = (
    "EPOCH_PREFETCH_SCHEMA_VERSION",
    "BoundedPrefetchRunResult",
    "EpochPrefetchLookupResult",
    "_HARD_WIRE_DRAIN_MULTIPLIER",
    "_MIN_HARD_WIRE_DRAIN_BYTES",
    "_utf8_prefix",
    "_terminate_process_group",
    "run_bounded_prefetch_subprocess",
    "_record_identity_key",
    "_read_sqlite_record",
    "_write_sqlite_record",
    "_read_file_record",
    "_write_file_record",
    "_matching_inline_record",
    "lookup_or_heal_epoch_prefetch_record",
    "persist_epoch_prefetch_record",
)


def test_epoch_prefetch_io_leaf_hygiene() -> None:
    leaf_metrics = module_metrics(EPOCH_PREFETCH_IO_PATH)
    leaf_source = EPOCH_PREFETCH_IO_PATH.read_text(encoding="utf-8")

    assert leaf_metrics["any_count"] == 0
    assert leaf_metrics["dict_any_count"] == 0
    assert "# type: ignore" not in leaf_source
    assert "# noqa" not in leaf_source

    # Confirm AST contains no `Any` identifier anywhere in the leaf module.
    tree = ast.parse(leaf_source, filename=str(EPOCH_PREFETCH_IO_PATH))
    assert not any(
        isinstance(node, ast.Name) and node.id == "Any"
        for node in ast.walk(tree)
    )

    # Confirm acyclic leaf imports (only stdlib + lower-layer quiet_turn_store).
    leaf_imports = resolved_imports(EPOCH_PREFETCH_IO_PATH, package_root=PACKAGE_ROOT)
    internal_imports = {mod for mod in leaf_imports if mod.startswith("loopx.")}
    assert internal_imports == {"loopx.control_plane.turn_driver.quiet_turn_store"}


def test_epoch_prefetch_reexports_all_moved_io_symbols_by_identity() -> None:
    for symbol in MOVED_SYMBOLS:
        assert getattr(epoch_prefetch, symbol) is getattr(epoch_prefetch_io, symbol)


def test_utf8_prefix_backs_off_continuation_bytes() -> None:
    encoded = "中中".encode("utf-8")
    full_text, full_truncated = _utf8_prefix(encoded, len(encoded))
    assert full_text == "中中"
    assert full_truncated is False

    # Cutting at byte 5 lands on a UTF-8 continuation byte (0x80..0xBF), which
    # `_utf8_prefix` backs off before decoding.
    clipped_text, clipped_truncated = _utf8_prefix(encoded, 5)
    assert clipped_truncated is True
    assert clipped_text.startswith("中")
    assert clipped_text == _utf8_prefix(encoded, 4)[0]


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX pipe selector contract")
def test_bounded_prefetch_subprocess_caps() -> None:
    ok = run_bounded_prefetch_subprocess(
        [sys.executable, "-c", "print('hello-prefetch')"],
        timeout_ms=5000,
        max_output_bytes=1024,
    )
    assert ok["exit_code"] == 0
    assert ok["timed_out"] is False
    assert ok["truncated"] is False
    assert ok["prefetched_output"].strip() == "hello-prefetch"
    assert ok["error_observation"] is None

    failed = run_bounded_prefetch_subprocess(
        [sys.executable, "-c", "import sys; sys.stderr.write('boom'); sys.exit(7)"],
        timeout_ms=5000,
        max_output_bytes=1024,
    )
    assert failed["exit_code"] == 7
    assert failed["timed_out"] is False
    assert failed["error_observation"] is not None
    assert "exit_code=7" in failed["error_observation"]
    assert "boom" in failed["error_observation"]

    timed_out = run_bounded_prefetch_subprocess(
        [sys.executable, "-c", "import time; time.sleep(5)"],
        timeout_ms=80,
        max_output_bytes=1024,
    )
    assert timed_out["exit_code"] is None
    assert timed_out["timed_out"] is True
    assert timed_out["error_observation"] == "prefetch_command timed out after 80ms"


@pytest.mark.skipif(os.name != "posix", reason="POSIX pipe and waitpid contract")
def test_partial_read_failure_discards_output_and_reaps_child(tmp_path, monkeypatch):
    pid_file = tmp_path / "child.pid"
    child = (
        "import os, pathlib, sys, time\n"
        "pathlib.Path(sys.argv[1]).write_text(str(os.getpid()))\n"
        "os.write(1, b'abcdef')\n"
        "time.sleep(10)"
    )
    read_prefix = bytearray()

    def interrupted_read(fd, size):
        if read_prefix:
            raise OSError("pipe read interrupted")
        chunk = os.read(fd, min(3, size))
        read_prefix.extend(chunk)
        return chunk

    local_os = Mock(wraps=os)
    local_os.name = os.name
    local_os.read = interrupted_read
    monkeypatch.setattr(epoch_prefetch_io, "os", local_os)
    result = run_bounded_prefetch_subprocess(
        [sys.executable, "-c", child, str(pid_file)], timeout_ms=5000, max_output_bytes=1024,
    )
    assert read_prefix == b"abc"
    assert result["executed"] is True
    assert result["raw_bytes_read"] == 3
    assert result["prefetched_output"] == ""
    assert result["exit_code"] is None
    assert result["timed_out"] is False
    assert result["error_observation"] == "prefetch_command could not collect output (OSError)"
    with pytest.raises(ChildProcessError):
        os.waitpid(int(pid_file.read_text()), os.WNOHANG)


def test_file_and_sqlite_mirror_persistence_healing_and_conflict(
    tmp_path: Path,
) -> None:
    file_store_dir = tmp_path / "prefetch_files"
    sqlite_path = tmp_path / "prefetch.sqlite"
    scope_key = "turn_driver:goal-1:turn-1"
    context_epoch = "epoch-1"
    command_sha256 = "a" * 64
    source_sha256 = "b" * 64
    key_hash = _record_identity_key(
        scope_key=scope_key,
        context_epoch=context_epoch,
        command_sha256=command_sha256,
        source_sha256=source_sha256,
    )
    file_path = file_store_dir / f"{key_hash}.json"
    sample_record: dict[str, object] = {
        "schema_version": "loopx_epoch_prefetch_receipt_v0",
        "operator": "KeepRaw",
        "context_epoch": context_epoch,
        "command_sha256": command_sha256,
        "source_ref": {"path": str(tmp_path / "source.txt"), "sha256": source_sha256},
        "receipt_sha256": "c" * 64,
    }

    # Initial miss before persistence.
    miss = lookup_or_heal_epoch_prefetch_record(
        file_path=file_path,
        sqlite_path=sqlite_path,
        scope_key=scope_key,
        context_epoch=context_epoch,
        command_sha256=command_sha256,
        source_sha256=source_sha256,
    )
    assert miss.record is None
    assert miss.conflict is False

    # Persist into both SQLite and File mirrors.
    persist_epoch_prefetch_record(
        file_path=file_path,
        sqlite_path=sqlite_path,
        scope_key=scope_key,
        context_epoch=context_epoch,
        command_sha256=command_sha256,
        source_sha256=source_sha256,
        record=sample_record,
    )
    envelope = json.loads(file_path.read_text(encoding="utf-8"))
    assert envelope["schema_version"] == EPOCH_PREFETCH_SCHEMA_VERSION
    assert envelope["record"]["receipt_sha256"] == "c" * 64

    # Delete File mirror -> lookup heals File from SQLite.
    file_path.unlink()
    healed_file = lookup_or_heal_epoch_prefetch_record(
        file_path=file_path,
        sqlite_path=sqlite_path,
        scope_key=scope_key,
        context_epoch=context_epoch,
        command_sha256=command_sha256,
        source_sha256=source_sha256,
    )
    assert healed_file.conflict is False
    assert healed_file.healed_file is True
    assert healed_file.healed_sqlite is False
    assert healed_file.record is not None
    assert healed_file.record["receipt_sha256"] == "c" * 64
    assert file_path.is_file()

    # Delete SQLite mirror -> lookup heals SQLite from File.
    sqlite_path.unlink()
    healed_sqlite = lookup_or_heal_epoch_prefetch_record(
        file_path=file_path,
        sqlite_path=sqlite_path,
        scope_key=scope_key,
        context_epoch=context_epoch,
        command_sha256=command_sha256,
        source_sha256=source_sha256,
    )
    assert healed_sqlite.conflict is False
    assert healed_sqlite.healed_file is False
    assert healed_sqlite.healed_sqlite is True
    with sqlite3.connect(sqlite_path) as conn:
        row = conn.execute(
            "SELECT receipt_sha256 FROM epoch_prefetch_records WHERE scope_key = ?",
            (scope_key,),
        ).fetchone()
    assert row == ("c" * 64,)

    # Tamper File receipt digest -> conflict detected and fail-closed on resolve.
    tampered = json.loads(file_path.read_text(encoding="utf-8"))
    tampered["record"]["receipt_sha256"] = "d" * 64
    file_path.write_text(json.dumps(tampered), encoding="utf-8")
    conflict = lookup_or_heal_epoch_prefetch_record(
        file_path=file_path,
        sqlite_path=sqlite_path,
        scope_key=scope_key,
        context_epoch=context_epoch,
        command_sha256=command_sha256,
        source_sha256=source_sha256,
    )
    assert conflict.conflict is True
    assert conflict.record is None


def test_todo_unit_settlement_dual_store_fails_closed_on_corruption_and_symlinks(tmp_path: Path) -> None:
    """Corrupt JSON, non-mapping JSON, corrupt SQLite, or symlinks fail closed instead of crashing or overwriting."""
    from loopx.control_plane.turn_driver import todo_unit_settlement as tus

    scope_key = "turn_unit:goal-a:agent-a"
    file_path = tmp_path / "semantic_unit_fold" / "state.json"
    sqlite_path = tmp_path / "turn_prefetch_state.sqlite"
    valid_state = {
        "schema_version": tus.SEMANTIC_UNIT_STORE_SCHEMA,
        "scope_key": scope_key,
        "anchors": {},
        "folds": {},
        "latest_committed_fold": None,
    }

    # Baseline round-trip & 0600 permissions via kernel atomic writer.
    tus._save_store_state(file_path, sqlite_path, scope_key, valid_state)
    assert (file_path.stat().st_mode & 0o777) == 0o600
    loaded, conflict = tus._read_store_state(file_path, sqlite_path, scope_key)
    assert conflict is False
    assert loaded == valid_state

    # 1. Non-mapping JSON in file store must fail closed (never silently overwrite from SQLite).
    file_path.write_text("[]", encoding="utf-8")
    loaded, conflict = tus._read_store_state(file_path, sqlite_path, scope_key)
    assert (loaded, conflict) == ({}, True)
    assert file_path.read_text(encoding="utf-8") == "[]"

    # 2. Truncated/invalid JSON in file store must fail closed without raising.
    file_path.write_text("{truncated", encoding="utf-8")
    assert tus._read_store_state(file_path, sqlite_path, scope_key) == ({}, True)

    # 3. Symlinked file store must fail closed.
    target = tmp_path / "real.json"
    target.write_text(json.dumps(valid_state), encoding="utf-8")
    file_path.unlink()
    file_path.symlink_to(target)
    assert tus._read_store_state(file_path, sqlite_path, scope_key) == ({}, True)
    file_path.unlink()

    # 4. Corrupt state_json row inside SQLite must fail closed without raising.
    tus._save_store_state(file_path, sqlite_path, scope_key, valid_state)
    with sqlite3.connect(sqlite_path) as conn:
        conn.execute(
            "UPDATE semantic_unit_fold_records SET state_json = ? WHERE scope_key = ?",
            ("{bad-json", scope_key),
        )
        conn.commit()
    assert tus._read_store_state(file_path, sqlite_path, scope_key) == ({}, True)

    # 5. Corrupt SQLite DB file must fail closed without raising.
    sqlite_path.write_bytes(b"not a valid sqlite database")
    assert tus._read_store_state(file_path, sqlite_path, scope_key) == ({}, True)

    # 6. Symlinked SQLite DB must fail closed.
    real_db = tmp_path / "real.sqlite"
    sqlite_path.unlink()
    tus._write_sqlite_state(real_db, scope_key, valid_state)
    sqlite_path.symlink_to(real_db)
    assert tus._read_store_state(file_path, sqlite_path, scope_key) == ({}, True)


def test_quiet_turn_store_rejects_symlinks_and_serializes_concurrent_reads_and_commits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Quiet-Turn File+SQLite reads and post-settlement commits serialize under lock and reject symlinks."""
    import threading
    from loopx.control_plane.turn_driver import quiet_turn_store as qts

    scope_key = "codex_context:goal-a:agent-a"
    quiet_file = tmp_path / "quiet_turn_state.json"
    sqlite_path = tmp_path / "epoch_prefetch.sqlite"

    # Symlinked file store and symlinked SQLite store both fail closed as state_corrupt.
    real_file = tmp_path / "real_quiet.json"
    real_file.write_text(
        json.dumps({"scope_key": scope_key, "state_digest": "digest-1"}), encoding="utf-8",
    )
    quiet_file.symlink_to(real_file)
    meta_symlink_file = qts.resolve_quiet_turn_metadata(
        scope_key=scope_key,
        file_path=quiet_file,
        sqlite_path=sqlite_path,
        enabled=True,
        current_state_digest="digest-1",
        record_if_changed=False,
    )
    assert meta_symlink_file.get("state_corrupt") is True
    assert meta_symlink_file.get("corrupt_stores") == ["file"]
    assert meta_symlink_file.get("skipped") is False
    quiet_file.unlink()

    real_db = tmp_path / "real_quiet.sqlite"
    qts.commit_quiet_turn_state(
        scope_key=scope_key,
        file_path=None,
        sqlite_path=real_db,
        state_digest="digest-1",
    )
    sqlite_path.symlink_to(real_db)
    meta_symlink_db = qts.resolve_quiet_turn_metadata(
        scope_key=scope_key,
        file_path=quiet_file,
        sqlite_path=sqlite_path,
        enabled=True,
        current_state_digest="digest-1",
        record_if_changed=False,
    )
    assert meta_symlink_db.get("state_corrupt") is True
    assert meta_symlink_db.get("corrupt_stores") == ["sqlite"]
    assert meta_symlink_db.get("skipped") is False
    sqlite_path.unlink()

    # Concurrent hook writes and post-settlement commits across File+SQLite must never split-brain.
    goal_root = tmp_path / "goals" / "goal-a"
    journal_path = goal_root / "turns" / "turn-1.json"
    journal_path.parent.mkdir(parents=True, exist_ok=True)
    plan = {
        "goal_id": "goal-a",
        "transaction": {"agent_id": "agent-a", "turn_key": "sha256:" + "a" * 64},
        "route": {"kind": "wait", "would_invoke_host": False},
        "work_contract": {"must_attempt": False, "quiet_noop_allowed": True},
    }
    settled = {"ok": True, "status": "committed"}

    # Verify commit_turn_quiet_state_after_success acquires exclusive_file_lock on target.file_path.
    locked_paths: list[Path] = []
    orig_lock = qts.exclusive_file_lock

    from contextlib import contextmanager

    @contextmanager
    def spy_lock(path: Path, *args, **kwargs):
        locked_paths.append(Path(path))
        with orig_lock(path, *args, **kwargs):
            yield

    monkeypatch.setattr(qts, "exclusive_file_lock", spy_lock)
    monkeypatch.setattr(epoch_prefetch, "exclusive_file_lock", spy_lock)

    qts.commit_turn_quiet_state_after_success(
        settled=settled,
        epoch_metadata={"quiet_turn": {"enabled": True, "skipped": False}},
        plan=plan,
        journal_path=journal_path,
        goal_id="goal-a",
        settlement_lineage={"agent_id": "agent-a"},
        options={"quiet_turn": {"enabled": True, "current_state_digest": "digest-init"}},
    )
    assert any(p.parent == goal_root / "quiet_turn" for p in locked_paths)

    locked_paths.clear()
    _ep, quiet_meta, _req = epoch_prefetch.prepare_turn_epoch_context(
        plan=plan,
        request={"turn_key": "sha256:" + "a" * 64},
        journal_path=journal_path,
        goal_id="goal-a",
        agent_id="agent-a",
        turn_key="sha256:" + "a" * 64,
        project=tmp_path,
        quiet_turn={"enabled": True, "current_state_digest": "digest-init"},
    )
    assert quiet_meta is not None and quiet_meta.get("state_conflict") is not True
    assert any(p.parent == goal_root / "quiet_turn" for p in locked_paths)

    # Multi-thread concurrent hook updates must remain conflict-free.
    hook_dir = tmp_path / "hook-dir"
    hook_dir.mkdir(mode=0o700)
    errors: list[BaseException] = []

    def worker(idx: int) -> None:
        try:
            for step in range(8):
                qts.resolve_codex_context_quiet_turn_hook(
                    hook_name="Stop",
                    state={"goal_id": "goal-a", "agent_id": "agent-a"},
                    event={
                        "quiet_turn": {
                            "enabled": True,
                            "quiet_noop_allowed": True,
                            "must_attempt": False,
                            "current_state_digest": f"digest-{idx}-{step}",
                        }
                    },
                    recovery=None,
                    root_dir=hook_dir,
                )
        except BaseException as exc:  # pragma: no cover - surfaced via assertion below
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    final_meta = qts.resolve_quiet_turn_metadata(
        scope_key="codex_context:goal-a:agent-a",
        file_path=hook_dir / "quiet_turn_state.json",
        sqlite_path=hook_dir / "epoch_prefetch.sqlite",
        enabled=True,
        current_state_digest="digest-final",
        record_if_changed=False,
    )
    assert final_meta.get("state_conflict") is not True
    assert final_meta.get("state_corrupt") is not True
