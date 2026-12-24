"""Bounded prefetch subprocess execution and durable File + SQLite replay IO.

This leaf module owns local process execution caps and once-only File + SQLite
replay record persistence for Stage-then-Swap EpochReset prefetch. Semantic
admission, anti-whitewashing receipt construction, token gating, and Turn
integration remain owned by `quota/stage_then_swap.ts` and `epoch_prefetch.py`.
"""
from __future__ import annotations

import codecs
from collections.abc import Mapping
from contextlib import closing
from dataclasses import dataclass
import json
import os
from pathlib import Path
import selectors
import signal
import sqlite3
import subprocess
import time
from typing import NotRequired, TypedDict

from .quiet_turn_store import (
    atomic_write_json as _atomic_write_json,
    init_turn_prefetch_sqlite_db as _init_sqlite_db,
    now_iso as _now_iso,
    sha256_text as _sha256_text,
)

EPOCH_PREFETCH_SCHEMA_VERSION = "loopx_epoch_prefetch_state_v0"
_HARD_WIRE_DRAIN_MULTIPLIER = 4
_MIN_HARD_WIRE_DRAIN_BYTES = 262_144


class BoundedPrefetchRunResult(TypedDict):
    """Structured outcome of one bounded read-only prefetch command execution."""

    executed: NotRequired[bool]
    exit_code: int | None
    timed_out: bool
    truncated: bool
    raw_bytes_read: int
    prefetched_output: str
    latency_ms: int
    error_observation: str | None


@dataclass(frozen=True)
class EpochPrefetchLookupResult:
    """Outcome of checking inline, File, and SQLite replay mirrors for one key."""

    record: dict[str, object] | None
    conflict: bool
    healed_file: bool
    healed_sqlite: bool


def _normalize_json_object(value: object) -> dict[str, object] | None:
    if not isinstance(value, Mapping):
        return None
    normalized: dict[str, object] = {}
    for key, item in value.items():
        if not isinstance(key, str):
            return None
        normalized[key] = item
    return normalized


def _utf8_prefix(data: bytes | bytearray, max_bytes: int, *, truncated: bool = False) -> tuple[str, bool]:
    if len(data) > max_bytes:
        data = data[:max_bytes]
        truncated = True
    # A byte cap may split a valid character. Replace incomplete input only at real EOF.
    decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
    text = decoder.decode(data, final=not truncated)
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text, truncated
    # Replacement characters can expand malformed bytes beyond the delivery limit.
    return encoded[:max_bytes].decode("utf-8", errors="ignore"), True


def _terminate_process_group(process: subprocess.Popen[bytes]) -> None:
    try:
        if os.name == "posix":
            os.killpg(process.pid, signal.SIGKILL)
        else:
            process.kill()
    except OSError:
        try:
            process.kill()
        except OSError:
            pass


def run_bounded_prefetch_subprocess(
    argv: list[str],
    *,
    timeout_ms: int,
    max_output_bytes: int,
    cwd: str | Path | None = None,
) -> BoundedPrefetchRunResult:
    """Execute one bounded single-shot read-only command under timeout and byte caps."""
    start = time.monotonic()
    hard_cap = max(max_output_bytes * _HARD_WIRE_DRAIN_MULTIPLIER, _MIN_HARD_WIRE_DRAIN_BYTES)
    deadline = start + (timeout_ms / 1000.0)
    stdout_kept = bytearray()
    stderr_kept = bytearray()
    raw_stdout_bytes = 0
    truncated = False
    timed_out = False
    hard_overflow = False

    process: subprocess.Popen[bytes] | None = None
    selector: selectors.BaseSelector | None = None
    try:
        process = subprocess.Popen(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            shell=False,
            cwd=str(cwd) if cwd is not None else None,
            start_new_session=(os.name == "posix"),
        )
        assert process.stdout is not None and process.stderr is not None
        selector = selectors.DefaultSelector()
        for pipe_stream, kind in ((process.stdout, "stdout"), (process.stderr, "stderr")):
            os.set_blocking(pipe_stream.fileno(), False)
            selector.register(pipe_stream, selectors.EVENT_READ, data=kind)

        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                timed_out = True
                _terminate_process_group(process)
                break
            events = selector.select(timeout=min(remaining, 0.1))
            if not events and process.poll() is not None and time.monotonic() >= deadline:
                timed_out = True
                _terminate_process_group(process)
                break
            for key, _ in events:
                try:
                    chunk = os.read(key.fd, 4096)
                except BlockingIOError:
                    continue
                if not chunk:
                    selector.unregister(key.fileobj)
                    continue
                if key.data == "stdout":
                    raw_stdout_bytes += len(chunk)
                    if len(stdout_kept) < max_output_bytes:
                        take = max_output_bytes - len(stdout_kept)
                        stdout_kept.extend(chunk[:take])
                    if raw_stdout_bytes > max_output_bytes:
                        truncated = True
                    if raw_stdout_bytes > hard_cap:
                        hard_overflow = True
                        _terminate_process_group(process)
                        selector.unregister(key.fileobj)
                        break
                else:
                    if len(stderr_kept) < 1024:
                        stderr_kept.extend(chunk[: 1024 - len(stderr_kept)])
            if hard_overflow:
                break

        if not timed_out and not hard_overflow:
            remaining = max(0.0, deadline - time.monotonic())
            try:
                exit_code: int | None = process.wait(timeout=remaining)
            except subprocess.TimeoutExpired:
                timed_out = True
                _terminate_process_group(process)
                process.wait()
                exit_code = None
        else:
            process.wait()
            exit_code = None if timed_out else -1
    except OSError as exc:
        if process is None:
            failure = "could not start"
        else:
            _terminate_process_group(process)
            process.wait()
            failure = "could not collect output"
        return {
            "executed": process is not None,
            "exit_code": None,
            "timed_out": timed_out,
            "truncated": truncated,
            "raw_bytes_read": raw_stdout_bytes,
            "prefetched_output": "",
            "latency_ms": max(0, int(round((time.monotonic() - start) * 1000))),
            "error_observation": f"prefetch_command {failure} ({type(exc).__name__})",
        }
    finally:
        if selector is not None:
            selector.close()
        if process is not None:
            if process.stdout is not None:
                process.stdout.close()
            if process.stderr is not None:
                process.stderr.close()

    latency_ms = max(0, int(round((time.monotonic() - start) * 1000)))
    output_text, truncated = _utf8_prefix(stdout_kept, max_output_bytes, truncated=truncated)
    stderr_text = stderr_kept.decode("utf-8", errors="replace").strip()
    error_observation: str | None = None
    if timed_out:
        error_observation = f"prefetch_command timed out after {timeout_ms}ms"
    elif hard_overflow:
        error_observation = f"prefetch_command exceeded hard output ceiling ({hard_cap} bytes)"
    elif exit_code != 0:
        detail = f": {stderr_text[:256]}" if stderr_text else ""
        error_observation = f"prefetch_command failed with exit_code={exit_code}{detail}"
    return {
        "exit_code": None if (timed_out or hard_overflow) else exit_code,
        "timed_out": timed_out,
        "truncated": truncated,
        "raw_bytes_read": raw_stdout_bytes,
        "prefetched_output": "" if hard_overflow else output_text,
        "latency_ms": latency_ms,
        "error_observation": error_observation,
    }


def _record_identity_key(
    *,
    scope_key: str,
    context_epoch: str,
    command_sha256: str,
    source_sha256: str,
) -> str:
    payload = json.dumps(
        {
            "scope_key": scope_key,
            "context_epoch": context_epoch,
            "command_sha256": command_sha256,
            "source_sha256": source_sha256,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return _sha256_text(payload)


def _inspect_sqlite_record(
    sqlite_path: Path,
    *,
    scope_key: str,
    context_epoch: str,
    command_sha256: str,
    source_sha256: str,
) -> tuple[dict[str, object] | None, bool]:
    if not (sqlite_path.exists() or sqlite_path.is_symlink()):
        return None, False
    if sqlite_path.is_symlink() or not sqlite_path.is_file():
        return None, True
    try:
        with closing(sqlite3.connect(sqlite_path, timeout=5.0)) as connection:
            has_table = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='epoch_prefetch_records'"
            ).fetchone()
            if has_table is None:
                return None, False
            row = connection.execute(
                """
                SELECT record_json, receipt_sha256
                FROM epoch_prefetch_records
                WHERE scope_key = ? AND context_epoch = ? AND command_sha256 = ? AND source_sha256 = ?
                """,
                (scope_key, context_epoch, command_sha256, source_sha256),
            ).fetchone()
    except (sqlite3.Error, OSError):
        return None, True
    if row is None:
        return None, False
    if not isinstance(row[0], str) or not isinstance(row[1], str) or not row[1]:
        return None, True
    try:
        record = _normalize_json_object(json.loads(row[0]))
    except (ValueError, RecursionError):
        return None, True
    if record is None or record.get("receipt_sha256") != row[1]:
        return None, True
    return record, False


def _read_sqlite_record(
    sqlite_path: Path,
    *,
    scope_key: str,
    context_epoch: str,
    command_sha256: str,
    source_sha256: str,
) -> dict[str, object] | None:
    record, _corrupt = _inspect_sqlite_record(
        sqlite_path,
        scope_key=scope_key,
        context_epoch=context_epoch,
        command_sha256=command_sha256,
        source_sha256=source_sha256,
    )
    return record


def _write_sqlite_record(
    sqlite_path: Path,
    *,
    scope_key: str,
    context_epoch: str,
    command_sha256: str,
    source_sha256: str,
    record: Mapping[str, object],
) -> None:
    sqlite_path.parent.mkdir(parents=True, exist_ok=True)
    receipt_sha256 = str(record.get("receipt_sha256") or "")
    operator = str(record.get("operator") or "KeepRaw")
    encoded = json.dumps(dict(record), ensure_ascii=False, sort_keys=True)
    with closing(sqlite3.connect(sqlite_path, timeout=5.0, isolation_level=None)) as connection:
        _init_sqlite_db(connection)
        connection.execute("BEGIN IMMEDIATE")
        try:
            existing = connection.execute(
                """
                SELECT receipt_sha256
                FROM epoch_prefetch_records
                WHERE scope_key = ? AND context_epoch = ? AND command_sha256 = ? AND source_sha256 = ?
                """,
                (scope_key, context_epoch, command_sha256, source_sha256),
            ).fetchone()
            if existing is None:
                connection.execute(
                    """
                    INSERT INTO epoch_prefetch_records (
                      scope_key, context_epoch, command_sha256, source_sha256,
                      receipt_sha256, operator, record_json, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        scope_key,
                        context_epoch,
                        command_sha256,
                        source_sha256,
                        receipt_sha256,
                        operator,
                        encoded,
                        _now_iso(),
                    ),
                )
            elif existing[0] != receipt_sha256:
                raise ValueError("Conflicting SQLite epoch_prefetch receipt")
            connection.execute("COMMIT")
        except BaseException:
            if connection.in_transaction:
                connection.execute("ROLLBACK")
            raise


def _inspect_file_record(
    file_path: Path,
    *,
    scope_key: str,
    context_epoch: str,
    command_sha256: str,
    source_sha256: str,
) -> tuple[dict[str, object] | None, bool]:
    if not (file_path.exists() or file_path.is_symlink()):
        return None, False
    if file_path.is_symlink() or not file_path.is_file():
        return None, True
    try:
        envelope = _normalize_json_object(json.loads(file_path.read_text(encoding="utf-8")))
    except (OSError, ValueError, RecursionError):
        return None, True
    if envelope is None or envelope.get("schema_version") != EPOCH_PREFETCH_SCHEMA_VERSION:
        return None, True
    identity = _normalize_json_object(envelope.get("identity"))
    record = _normalize_json_object(envelope.get("record"))
    receipt_sha = record.get("receipt_sha256") if record is not None else None
    if (
        identity is None
        or identity.get("scope_key") != scope_key
        or identity.get("context_epoch") != context_epoch
        or identity.get("command_sha256") != command_sha256
        or identity.get("source_sha256") != source_sha256
        or record is None
        or not isinstance(receipt_sha, str)
        or not receipt_sha
    ):
        return None, True
    return record, False


def _read_file_record(
    file_path: Path,
    *,
    scope_key: str,
    context_epoch: str,
    command_sha256: str,
    source_sha256: str,
) -> dict[str, object] | None:
    record, _corrupt = _inspect_file_record(
        file_path,
        scope_key=scope_key,
        context_epoch=context_epoch,
        command_sha256=command_sha256,
        source_sha256=source_sha256,
    )
    return record


def _write_file_record(
    file_path: Path,
    *,
    scope_key: str,
    context_epoch: str,
    command_sha256: str,
    source_sha256: str,
    record: Mapping[str, object],
) -> None:
    _atomic_write_json(
        file_path,
        {
            "schema_version": EPOCH_PREFETCH_SCHEMA_VERSION,
            "identity": {
                "scope_key": scope_key,
                "context_epoch": context_epoch,
                "command_sha256": command_sha256,
                "source_sha256": source_sha256,
            },
            "record": dict(record),
            "recorded_at": _now_iso(),
        },
    )


def _matching_inline_record(
    candidate: object,
    *,
    context_epoch: str,
    command_sha256: str,
    source_sha256: str,
) -> dict[str, object] | None:
    normalized = _normalize_json_object(candidate)
    if normalized is None:
        return None
    if normalized.get("context_epoch") != context_epoch:
        return None
    if normalized.get("command_sha256") != command_sha256:
        return None
    ref = _normalize_json_object(normalized.get("source_ref"))
    candidate_source_sha = str(ref.get("sha256") or "") if ref is not None else ""
    if candidate_source_sha != source_sha256:
        return None
    if not isinstance(normalized.get("receipt_sha256"), str):
        return None
    return normalized


def lookup_or_heal_epoch_prefetch_record(
    *,
    file_path: Path,
    sqlite_path: Path,
    scope_key: str,
    context_epoch: str,
    command_sha256: str,
    source_sha256: str,
    existing_inline_record: object = None,
) -> EpochPrefetchLookupResult:
    """Read inline, File, and SQLite mirrors, detecting corruption/conflicts or healing a missing mirror."""
    inline_record = _matching_inline_record(
        existing_inline_record,
        context_epoch=context_epoch,
        command_sha256=command_sha256,
        source_sha256=source_sha256,
    )
    file_record, file_corrupt = _inspect_file_record(
        file_path,
        scope_key=scope_key,
        context_epoch=context_epoch,
        command_sha256=command_sha256,
        source_sha256=source_sha256,
    )
    sqlite_record, sqlite_corrupt = _inspect_sqlite_record(
        sqlite_path,
        scope_key=scope_key,
        context_epoch=context_epoch,
        command_sha256=command_sha256,
        source_sha256=source_sha256,
    )
    if file_corrupt or sqlite_corrupt:
        return EpochPrefetchLookupResult(
            record=None,
            conflict=True,
            healed_file=False,
            healed_sqlite=False,
        )
    observed = [rec for rec in (inline_record, file_record, sqlite_record) if rec is not None]
    if not observed:
        return EpochPrefetchLookupResult(
            record=None,
            conflict=False,
            healed_file=False,
            healed_sqlite=False,
        )
    receipts = {str(rec.get("receipt_sha256") or "") for rec in observed}
    if len(receipts) != 1:
        return EpochPrefetchLookupResult(
            record=None,
            conflict=True,
            healed_file=False,
            healed_sqlite=False,
        )
    reused = dict(observed[0])
    try:
        if file_record is None:
            _write_file_record(
                file_path,
                scope_key=scope_key,
                context_epoch=context_epoch,
                command_sha256=command_sha256,
                source_sha256=source_sha256,
                record=reused,
            )
        if sqlite_record is None:
            _write_sqlite_record(
                sqlite_path,
                scope_key=scope_key,
                context_epoch=context_epoch,
                command_sha256=command_sha256,
                source_sha256=source_sha256,
                record=reused,
            )
    except (OSError, sqlite3.Error, ValueError):
        return EpochPrefetchLookupResult(
            record=None,
            conflict=True,
            healed_file=False,
            healed_sqlite=False,
        )
    return EpochPrefetchLookupResult(
        record=reused,
        conflict=False,
        healed_file=file_record is None,
        healed_sqlite=sqlite_record is None,
    )


def persist_epoch_prefetch_record(
    *,
    file_path: Path,
    sqlite_path: Path,
    scope_key: str,
    context_epoch: str,
    command_sha256: str,
    source_sha256: str,
    record: Mapping[str, object],
) -> None:
    """Persist one Stage-then-Swap receipt in both SQLite and File mirrors."""
    _write_sqlite_record(
        sqlite_path,
        scope_key=scope_key,
        context_epoch=context_epoch,
        command_sha256=command_sha256,
        source_sha256=source_sha256,
        record=record,
    )
    _write_file_record(
        file_path,
        scope_key=scope_key,
        context_epoch=context_epoch,
        command_sha256=command_sha256,
        source_sha256=source_sha256,
        record=record,
    )
