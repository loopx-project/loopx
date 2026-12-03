"""Contract and real-IO parity tests for `epoch_prefetch_io` extraction."""
from __future__ import annotations

import ast
import json
from pathlib import Path
import sqlite3
import sys

import pytest

from loopx.canary.maintainability_ratchet import (
    MODULE_LINE_LIMIT,
    module_metrics,
    resolved_imports,
)
from loopx.control_plane.turn_driver import epoch_prefetch, epoch_prefetch_io
from loopx.control_plane.turn_driver.epoch_prefetch import (
    resolve_or_execute_epoch_prefetch,
)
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
EPOCH_PREFETCH_PATH = PACKAGE_ROOT / "control_plane" / "turn_driver" / "epoch_prefetch.py"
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


def test_epoch_prefetch_module_budget_and_leaf_hygiene() -> None:
    parent_metrics = module_metrics(EPOCH_PREFETCH_PATH)
    leaf_metrics = module_metrics(EPOCH_PREFETCH_IO_PATH)
    leaf_source = EPOCH_PREFETCH_IO_PATH.read_text(encoding="utf-8")

    assert parent_metrics["lines"] < MODULE_LINE_LIMIT
    assert parent_metrics["lines"] <= 1800
    assert leaf_metrics["lines"] <= 550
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


def test_utf8_prefix_and_bounded_subprocess_caps() -> None:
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


def test_file_and_sqlite_mirror_persistence_healing_and_conflict(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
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

    # Verify monkeypatch seam on `epoch_prefetch.run_bounded_prefetch_subprocess`
    # and once-only replay through `resolve_or_execute_epoch_prefetch`.
    calls: list[list[str]] = []
    real_runner = epoch_prefetch.run_bounded_prefetch_subprocess

    def spy_runner(
        argv: list[str],
        *,
        timeout_ms: int,
        max_output_bytes: int,
        cwd: str | Path | None = None,
    ) -> epoch_prefetch_io.BoundedPrefetchRunResult:
        calls.append(list(argv))
        return real_runner(
            argv,
            timeout_ms=timeout_ms,
            max_output_bytes=max_output_bytes,
            cwd=cwd,
        )

    monkeypatch.setattr(epoch_prefetch, "run_bounded_prefetch_subprocess", spy_runner)
    source_file = tmp_path / "capture.txt"
    source_file.write_text("line1\nline2\n" * 200, encoding="utf-8")
    import hashlib

    source_digest = hashlib.sha256(source_file.read_bytes()).hexdigest()
    cfg = {
        "enabled": True,
        "prefetch_command": ["head", "-n", "2", str(source_file)],
        "timeout_ms": 5000,
        "max_output_bytes": 4096,
    }
    first = resolve_or_execute_epoch_prefetch(
        epoch_prefetch=cfg,
        scope_key="turn_driver:goal-2:turn-1",
        context_epoch="epoch-2",
        file_store_dir=tmp_path / "run_files",
        sqlite_path=tmp_path / "run.sqlite",
        source_ref={"path": str(source_file), "sha256": source_digest},
        cwd=tmp_path,
    )
    assert first is not None
    assert first["executed"] is True
    assert first["replayed"] is False
    assert len(calls) == 1

    second = resolve_or_execute_epoch_prefetch(
        epoch_prefetch=cfg,
        scope_key="turn_driver:goal-2:turn-1",
        context_epoch="epoch-2",
        file_store_dir=tmp_path / "run_files",
        sqlite_path=tmp_path / "run.sqlite",
        source_ref={"path": str(source_file), "sha256": source_digest},
        cwd=tmp_path,
    )
    assert second is not None
    assert second["executed"] is False
    assert second["replayed"] is True
    assert second["receipt_sha256"] == first["receipt_sha256"]
    assert len(calls) == 1
