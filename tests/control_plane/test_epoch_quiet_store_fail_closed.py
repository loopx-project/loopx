"""Fail-closed durability and epoch-rotation tests for epoch_prefetch and quiet_turn stores."""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from loopx.control_plane.turn_driver import codex_context, epoch_prefetch, quiet_turn_store
from loopx.control_plane.turn_driver.decision_capture import write_decision_capture
from loopx.control_plane.turn_driver.epoch_prefetch_io import (
    _record_identity_key,
    lookup_or_heal_epoch_prefetch_record,
    persist_epoch_prefetch_record,
)
from loopx.control_plane.turn_driver.quiet_turn_store import (
    QUIET_TURN_SKIP_SCHEMA_VERSION,
    _load_or_heal_quiet_turn_skip_receipt,
    _write_sqlite_skip_receipt_once,
    atomic_write_json,
    has_quiet_turn_skip_store,
    read_regular_json_file,
    resolve_quiet_turn_metadata,
)


@pytest.mark.skipif(os.name != "posix", reason="codex_context lock requires POSIX")
def test_direct_session_start_compact_binds_epoch_prefetch_to_rotated_epoch_and_replays_once(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Direct SessionStart(compact) rotating context_epoch must stamp and replay under the NEW epoch."""
    ctx_dir = tmp_path / "ctx"
    ctx_dir.mkdir(mode=0o700)
    cwd = tmp_path / "repo"
    cwd.mkdir()
    capture_file = tmp_path / "capture.json"
    capture_sha = write_decision_capture(capture_file, {"big_payload": "data " * 500})

    codex_context._save(
        ctx_dir,
        {
            "session_id": "s-direct-compact",
            "cwd": str(cwd),
            "context_epoch": "epoch-old",
            "goal_id": "goal-direct",
            "agent_id": "agent-direct",
            "candidate": {"capture_bytes_verified": True},
            "recovery": {
                "path": str(capture_file),
                "sha256": capture_sha,
                "command": f"read {capture_file}",
            },
        },
    )

    runs = 0
    real_run = epoch_prefetch.run_bounded_prefetch_subprocess

    def counted_run(*args: Any, **kwargs: Any) -> epoch_prefetch.BoundedPrefetchRunResult:
        nonlocal runs
        runs += 1
        return real_run(*args, **kwargs)

    monkeypatch.setattr(epoch_prefetch, "run_bounded_prefetch_subprocess", counted_run)
    cfg = {
        "enabled": True,
        "initiator": "hook",
        "prefetch_command": ["pwd"],
        "timeout_ms": 5000,
        "max_output_bytes": 4096,
        "min_net_savings_tokens": 1,
    }
    event = {
        "session_id": "s-direct-compact",
        "cwd": str(cwd),
        "hook_event_name": "SessionStart",
        "source": "compact",
        "epoch_prefetch": cfg,
    }

    res1 = codex_context.codex_context_hook(str(ctx_dir), event)
    ep1 = res1["hookSpecificOutput"]["epochPrefetch"]
    saved = codex_context._state(ctx_dir)
    rotated_epoch = saved["context_epoch"]
    assert rotated_epoch != "epoch-old"
    assert ep1["context_epoch"] == rotated_epoch
    assert saved["epoch_prefetch"]["context_epoch"] == rotated_epoch
    assert ep1["replayed"] is False
    assert ep1["executed"] is True
    assert runs == 1

    # Second SessionStart(compact) in the same rotated epoch must replay without re-executing.
    res2 = codex_context.codex_context_hook(str(ctx_dir), event)
    ep2 = res2["hookSpecificOutput"]["epochPrefetch"]
    assert ep2["context_epoch"] == rotated_epoch
    assert ep2["replayed"] is True
    assert ep2["executed"] is False
    assert runs == 1


def test_epoch_prefetch_io_fails_closed_on_corrupt_and_symlinked_mirrors(
    tmp_path: Path,
) -> None:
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
    file_path = tmp_path / "prefetch" / f"{key_hash}.json"
    sqlite_path = tmp_path / "prefetch.sqlite"
    sample_record: dict[str, object] = {
        "schema_version": "loopx_epoch_prefetch_receipt_v0",
        "operator": "KeepRaw",
        "context_epoch": context_epoch,
        "command_sha256": command_sha256,
        "source_ref": {"path": str(tmp_path / "source.txt"), "sha256": source_sha256},
        "receipt_sha256": "c" * 64,
    }
    persist_epoch_prefetch_record(
        file_path=file_path,
        sqlite_path=sqlite_path,
        scope_key=scope_key,
        context_epoch=context_epoch,
        command_sha256=command_sha256,
        source_sha256=source_sha256,
        record=sample_record,
    )

    # Corrupt JSON in File mirror -> conflict=True and corrupt bytes are NOT overwritten.
    file_path.write_text("{broken-json", encoding="utf-8")
    corrupt_file = lookup_or_heal_epoch_prefetch_record(
        file_path=file_path,
        sqlite_path=sqlite_path,
        scope_key=scope_key,
        context_epoch=context_epoch,
        command_sha256=command_sha256,
        source_sha256=source_sha256,
    )
    assert corrupt_file.conflict is True
    assert corrupt_file.record is None
    assert file_path.read_text(encoding="utf-8") == "{broken-json"

    # Corrupt SQLite mirror -> conflict=True without raising sqlite3.DatabaseError.
    file_path.unlink()
    sqlite_path.write_bytes(b"not-a-valid-sqlite-database")
    corrupt_sqlite = lookup_or_heal_epoch_prefetch_record(
        file_path=file_path,
        sqlite_path=sqlite_path,
        scope_key=scope_key,
        context_epoch=context_epoch,
        command_sha256=command_sha256,
        source_sha256=source_sha256,
    )
    assert corrupt_sqlite.conflict is True
    assert corrupt_sqlite.record is None

    if os.name == "posix":
        outside_file = tmp_path / "outside.json"
        outside_file.write_text('{"secret": true}\n', encoding="utf-8")
        file_path.symlink_to(outside_file)
        sqlite_path.unlink()
        sym_file = lookup_or_heal_epoch_prefetch_record(
            file_path=file_path,
            sqlite_path=sqlite_path,
            scope_key=scope_key,
            context_epoch=context_epoch,
            command_sha256=command_sha256,
            source_sha256=source_sha256,
        )
        assert sym_file.conflict is True
        assert sym_file.record is None
        with pytest.raises(ValueError, match="symlink"):
            persist_epoch_prefetch_record(
                file_path=file_path,
                sqlite_path=sqlite_path,
                scope_key=scope_key,
                context_epoch=context_epoch,
                command_sha256=command_sha256,
                source_sha256=source_sha256,
                record=sample_record,
            )
        assert outside_file.read_text(encoding="utf-8") == '{"secret": true}\n'
        assert not sqlite_path.exists()

        # Dangling symlink on sqlite_path or -wal sidecar must fail closed on both read & write.
        file_path.unlink()
        outside_db = tmp_path / "outside_never_created.sqlite"
        sqlite_path.symlink_to(outside_db)
        sym_sqlite = lookup_or_heal_epoch_prefetch_record(
            file_path=file_path,
            sqlite_path=sqlite_path,
            scope_key=scope_key,
            context_epoch=context_epoch,
            command_sha256=command_sha256,
            source_sha256=source_sha256,
        )
        assert sym_sqlite.conflict is True
        with pytest.raises(ValueError, match="symlink"):
            persist_epoch_prefetch_record(
                file_path=file_path,
                sqlite_path=sqlite_path,
                scope_key=scope_key,
                context_epoch=context_epoch,
                command_sha256=command_sha256,
                source_sha256=source_sha256,
                record=sample_record,
            )
        assert not outside_db.exists()

        sqlite_path.unlink()
        wal_sidecar = sqlite_path.with_name(f"{sqlite_path.name}-wal")
        wal_sidecar.symlink_to(outside_db)
        assert lookup_or_heal_epoch_prefetch_record(
            file_path=file_path,
            sqlite_path=sqlite_path,
            scope_key=scope_key,
            context_epoch=context_epoch,
            command_sha256=command_sha256,
            source_sha256=source_sha256,
        ).conflict is True
        with pytest.raises(ValueError, match="sidecar"):
            persist_epoch_prefetch_record(
                file_path=file_path,
                sqlite_path=sqlite_path,
                scope_key=scope_key,
                context_epoch=context_epoch,
                command_sha256=command_sha256,
                source_sha256=source_sha256,
                record=sample_record,
            )


def test_quiet_turn_store_rejects_symlinks_dangling_symlinks_and_oversized_files(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scope_key = "turn_quiet:goal-1:agent-1"
    digest = "1" * 64
    file_path = tmp_path / "quiet_state.json"
    sqlite_path = tmp_path / "quiet_state.sqlite"

    # Oversized JSON file fails closed via read_regular_json_file and resolve_quiet_turn_metadata.
    file_path.write_text(json.dumps({"scope_key": scope_key, "state_digest": digest, "pad": "x" * 256}), encoding="utf-8")
    with pytest.raises(ValueError, match="exceeds maximum size"):
        read_regular_json_file(file_path, label="test state", max_bytes=64)
    monkeypatch.setattr(quiet_turn_store, "MAX_TURN_STATE_JSON_BYTES", 64)
    oversized_meta = resolve_quiet_turn_metadata(
        scope_key=scope_key,
        file_path=file_path,
        sqlite_path=sqlite_path,
        current_state_digest=digest,
        record_if_changed=True,
    )
    assert oversized_meta["state_corrupt"] is True
    assert oversized_meta["reason"] == "state_corrupt"
    assert oversized_meta["corrupt_stores"] == ["file"]
    assert oversized_meta["skipped"] is False
    monkeypatch.undo()
    file_path.unlink()

    if os.name == "posix":
        # atomic_write_json refuses to overwrite symlinked target.
        outside = tmp_path / "outside_target.json"
        outside.write_text('{"keep": true}\n', encoding="utf-8")
        file_path.symlink_to(outside)
        with pytest.raises(ValueError, match="symlink"):
            atomic_write_json(file_path, {"overwrite": True})
        assert outside.read_text(encoding="utf-8") == '{"keep": true}\n'

        # resolve_quiet_turn_metadata marks symlinked file as state_corrupt without writing through it.
        sym_meta = resolve_quiet_turn_metadata(
            scope_key=scope_key,
            file_path=file_path,
            sqlite_path=sqlite_path,
            current_state_digest=digest,
            record_if_changed=True,
        )
        assert sym_meta["state_corrupt"] is True
        assert "file" in sym_meta["corrupt_stores"]
        assert not sqlite_path.exists()
        file_path.unlink()

        # Dangling symlink on sqlite_path marks sqlite as corrupt and never creates outside file.
        dangling_target = tmp_path / "never_created.sqlite"
        sqlite_path.symlink_to(dangling_target)
        dangling_meta = resolve_quiet_turn_metadata(
            scope_key=scope_key,
            file_path=file_path,
            sqlite_path=sqlite_path,
            current_state_digest=digest,
            record_if_changed=True,
        )
        assert dangling_meta["state_corrupt"] is True
        assert "sqlite" in dangling_meta["corrupt_stores"]
        assert not dangling_target.exists()
        assert not file_path.exists()
        sqlite_path.unlink()

        # Skip receipt store detects and rejects dangling symlinks on both File & SQLite paths.
        turn_key = "sha256:" + ("2" * 64)
        journal_path = tmp_path / "goals" / "goal-1" / "turns" / ("2" * 64 + ".json")
        _, skip_file, skip_sqlite = quiet_turn_store._quiet_turn_skip_paths(journal_path, turn_key)
        skip_file.parent.mkdir(parents=True, exist_ok=True)
        skip_file.symlink_to(tmp_path / "missing_skip_target.json")
        assert has_quiet_turn_skip_store(journal_path, turn_key) is True
        with pytest.raises(ValueError, match="symlink"):
            _load_or_heal_quiet_turn_skip_receipt(
                skip_file=skip_file,
                sqlite_path=skip_sqlite,
                goal_id="goal-1",
                agent_id="agent-1",
                turn_key=turn_key,
                scope_key=scope_key,
            )
        skip_file.unlink()
        skip_sqlite.symlink_to(dangling_target)
        with pytest.raises(ValueError, match="symlink"):
            _write_sqlite_skip_receipt_once(
                skip_sqlite,
                {
                    "schema_version": QUIET_TURN_SKIP_SCHEMA_VERSION,
                    "turn_key": turn_key,
                    "scope_key": scope_key,
                    "state_digest": digest,
                    "recorded_at": "2026-12-26T00:00:00Z",
                    "quiet_turn": {"skipped": True},
                },
            )
        assert not dangling_target.exists()
