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


def test_lookup_or_heal_epoch_prefetch_fails_closed_on_corruption_tampering_and_symlinks(
    tmp_path: Path,
) -> None:
    """Corrupt/tampered/symlinked File or SQLite mirrors fail closed with conflict=True instead of overwriting or crashing."""
    scope_key = "turn_prefetch:goal-corrupt:agent-a"
    context_epoch = "epoch-corrupt-1"
    command_sha256 = "a" * 64
    source_sha256 = "b" * 64
    file_path = tmp_path / "prefetch" / "record.json"
    sqlite_path = tmp_path / "prefetch.sqlite"
    record = {
        "schema_version": "loopx_epoch_prefetch_receipt_v0",
        "operator": "EpochReset",
        "context_epoch": context_epoch,
        "command_sha256": command_sha256,
        "source_ref": {"path": str(tmp_path / "src.json"), "sha256": source_sha256},
        "receipt_sha256": "c" * 64,
    }
    persist_epoch_prefetch_record(
        file_path=file_path,
        sqlite_path=sqlite_path,
        scope_key=scope_key,
        context_epoch=context_epoch,
        command_sha256=command_sha256,
        source_sha256=source_sha256,
        record=record,
    )

    def lookup():
        return lookup_or_heal_epoch_prefetch_record(
            file_path=file_path,
            sqlite_path=sqlite_path,
            scope_key=scope_key,
            context_epoch=context_epoch,
            command_sha256=command_sha256,
            source_sha256=source_sha256,
        )

    # 1. Corrupt JSON in File mirror must fail closed (never silently healed over by SQLite).
    file_path.write_text("{truncated", encoding="utf-8")
    res = lookup()
    assert res.conflict is True and res.record is None and res.healed_file is False
    assert file_path.read_text(encoding="utf-8") == "{truncated"

    # 2. Tampered identity / wrong schema in File mirror must fail closed.
    file_path.write_text(json.dumps({"schema_version": "wrong", "record": record}), encoding="utf-8")
    res = lookup()
    assert res.conflict is True and res.record is None

    # 3. Symlinked File mirror must fail closed (never overwrite target).
    real_target = tmp_path / "real_record.json"
    real_target.write_text("do-not-overwrite", encoding="utf-8")
    file_path.unlink()
    file_path.symlink_to(real_target)
    res = lookup()
    assert res.conflict is True and res.record is None
    assert real_target.read_text(encoding="utf-8") == "do-not-overwrite"
    file_path.unlink()

    # Restore clean pair for SQLite checks.
    persist_epoch_prefetch_record(
        file_path=file_path,
        sqlite_path=sqlite_path,
        scope_key=scope_key,
        context_epoch=context_epoch,
        command_sha256=command_sha256,
        source_sha256=source_sha256,
        record=record,
    )

    # 4. Tampered SQLite record_json (mismatched receipt_sha256) must fail closed.
    with sqlite3.connect(sqlite_path) as conn:
        conn.execute(
            "UPDATE epoch_prefetch_records SET record_json = ? WHERE scope_key = ?",
            (json.dumps({**record, "receipt_sha256": "e" * 64}), scope_key),
        )
        conn.commit()
    res = lookup()
    assert res.conflict is True and res.record is None

    # 5. Corrupt JSON in SQLite record_json must fail closed without raising.
    with sqlite3.connect(sqlite_path) as conn:
        conn.execute(
            "UPDATE epoch_prefetch_records SET record_json = ? WHERE scope_key = ?",
            ("{bad-json", scope_key),
        )
        conn.commit()
    res = lookup()
    assert res.conflict is True and res.record is None

    # 6. Corrupt SQLite DB file must fail closed without raising.
    sqlite_path.write_bytes(b"not a sqlite database")
    res = lookup()
    assert res.conflict is True and res.record is None

    # 7. Symlinked SQLite DB must fail closed.
    real_db = tmp_path / "real_prefetch.sqlite"
    sqlite_path.unlink()
    persist_epoch_prefetch_record(
        file_path=tmp_path / "other.json",
        sqlite_path=real_db,
        scope_key=scope_key,
        context_epoch=context_epoch,
        command_sha256=command_sha256,
        source_sha256=source_sha256,
        record=record,
    )
    sqlite_path.symlink_to(real_db)
    res = lookup()
    assert res.conflict is True and res.record is None

    # 8. End-to-end: resolve_or_execute_epoch_prefetch fails closed to KeepRaw without running command.
    called = {"count": 0}

    def fail_if_executed(*args, **kwargs):
        called["count"] += 1
        raise AssertionError("prefetch_command must not execute when mirror is corrupt/symlinked")

    resolved = epoch_prefetch.resolve_or_execute_epoch_prefetch(
        epoch_prefetch={
            "enabled": True,
            "initiator": "turn_driver",
            "prefetch_command": ["echo", "hi"],
            "timeout_ms": 2000,
            "max_output_bytes": 256,
        },
        scope_key=scope_key,
        context_epoch=context_epoch,
        file_store_dir=tmp_path / "e2e_store",
        sqlite_path=sqlite_path,
        failure_facts=["preserve failure fact"],
        open_obligations=["preserve obligation"],
        source_ref={"path": str(tmp_path / "src.json"), "sha256": source_sha256},
        baseline_bytes=5000,
        runner=fail_if_executed,
    )
    assert resolved is not None
    assert resolved["operator"] == "KeepRaw"
    assert resolved["fallback_reason"] == "state_conflict"
    assert resolved["executed"] is False
    assert called["count"] == 0
    assert resolved["preserved_failure_facts"] == ["preserve failure fact"]
    assert resolved["preserved_open_obligations"] == ["preserve obligation"]
