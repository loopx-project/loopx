"""Fail-closed archival rotation for bloated native Chat session journals and turn files."""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
from typing import Protocol
import uuid

from ...control_plane.runtime.time import chronology_key
from ...file_lock import exclusive_file_lock, write_bytes_atomic, write_json_atomic


CHAT_SESSION_ARCHIVE_MANIFEST_SCHEMA_VERSION = "loopx_chat_session_archive_manifest_v1"
DEFAULT_RETAIN_MESSAGES = 200
DEFAULT_RETAIN_TURNS = 80
_STALE_TURN_LOCK_SUFFIXES = (".json.lock", ".events.jsonl.lock", ".execution.lock")


class SessionArchiveStoreProtocol(Protocol):
    """Subset of ``ChatSessionStore`` needed for locked archival rotation."""

    def _session_dir(self, session_id: str) -> Path: ...

    def _locked_session_path(self, session_id: str, operation: str): ...

    def load_session(self, session_id: str) -> dict[str, object] | None: ...

    def flush_events(self, session_id: str, turn_id: str) -> int: ...

    def invalidate_session_caches(
        self,
        session_id: str,
        *,
        archived_turn_ids: tuple[str, ...] = (),
    ) -> None: ...


@dataclass(frozen=True)
class _TurnEntry:
    turn_id: str
    json_path: Path
    events_path: Path | None
    sort_key: tuple[tuple[int, datetime, str], int, str]


def _validate_non_negative_int(value: int, *, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError(f"{field} must be a non-negative integer")
    return value


def _partition_jsonl_bytes(raw_bytes: bytes, retain_count: int) -> tuple[bytes, bytes, int, int]:
    """Partition raw JSONL bytes into an archived prefix and retained suffix without altering bytes."""
    if not raw_bytes:
        return b"", b"", 0, 0
    parts = raw_bytes.split(b"\n")
    if raw_bytes.endswith(b"\n"):
        lines = [part + b"\n" for part in parts[:-1]]
    else:
        lines = [part + b"\n" for part in parts[:-1]] + [parts[-1]]
    total = len(lines)
    cut = total if retain_count == 0 else max(0, total - retain_count)
    archived_payload = b"".join(lines[:cut])
    retained_payload = b"".join(lines[cut:])
    return archived_payload, retained_payload, cut, total - cut


def _collect_string_tokens(value: object, out: set[str]) -> None:
    if isinstance(value, str):
        if value:
            out.add(value)
        return
    if isinstance(value, Mapping):
        for item in value.values():
            _collect_string_tokens(item, out)
        return
    if isinstance(value, list | tuple):
        for item in value:
            _collect_string_tokens(item, out)


def _referenced_turn_ids(
    session: Mapping[str, object],
    retained_payload: bytes,
    known_turn_ids: set[str],
) -> set[str]:
    candidates: set[str] = set()
    active_turn_id = session.get("active_turn_id")
    if isinstance(active_turn_id, str) and active_turn_id:
        candidates.add(active_turn_id)
    for key in ("native_working_checkpoint", "parked_native_working", "answer_review"):
        if key in session:
            _collect_string_tokens(session.get(key), candidates)
    for raw_line in retained_payload.split(b"\n"):
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            row = json.loads(stripped)
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("retained messages.jsonl contains invalid JSON") from exc
        if not isinstance(row, dict):
            raise ValueError("retained messages.jsonl row must be a JSON object")
        turn_id = row.get("turn_id")
        if isinstance(turn_id, str) and turn_id:
            candidates.add(turn_id)
    return candidates & known_turn_ids


def _inspect_turns(
    turns_dir: Path,
    *,
    session_id: str,
    turn_schema_version: str,
    terminal_turn_states: set[str],
    read_json: object,
) -> list[_TurnEntry]:
    if not turns_dir.exists():
        return []
    entries: list[_TurnEntry] = []
    for path in sorted(turns_dir.iterdir(), key=lambda p: p.name):
        name = path.name
        if not name.endswith(".json") or name.endswith(".events.json"):
            continue
        turn_id = path.stem
        try:
            payload = read_json(path) if callable(read_json) else json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as exc:
            raise ValueError(f"cannot inspect turn {turn_id} before archival") from exc
        if (
            not isinstance(payload, dict)
            or payload.get("schema_version") != turn_schema_version
            or payload.get("session_id") != session_id
            or payload.get("turn_id") != turn_id
        ):
            raise ValueError(f"turn {turn_id} metadata is invalid; refusing archive")
        status = payload.get("status")
        if not isinstance(status, str) or status not in terminal_turn_states:
            raise ValueError(
                f"cannot archive session while turn {turn_id} has non-terminal status {status!r}"
            )
        ts = (
            payload.get("completed_at")
            or payload.get("last_activity_at")
            or payload.get("updated_at")
            or payload.get("created_at")
        )
        try:
            mtime_ns = path.stat().st_mtime_ns
        except OSError:
            mtime_ns = 0
        events_candidate = turns_dir / f"{turn_id}.events.jsonl"
        entries.append(
            _TurnEntry(
                turn_id=turn_id,
                json_path=path,
                events_path=events_candidate if events_candidate.exists() else None,
                sort_key=(chronology_key(ts), mtime_ns, turn_id),
            )
        )
    entries.sort(key=lambda item: item.sort_key)
    return entries


def _turns_dir_stats(turns_dir: Path) -> tuple[int, int]:
    if not turns_dir.exists():
        return 0, 0
    file_count = 0
    total_bytes = 0
    with os.scandir(turns_dir) as it:
        for entry in it:
            if not entry.is_file(follow_symlinks=False):
                continue
            file_count += 1
            with suppress(OSError):
                total_bytes += entry.stat(follow_symlinks=False).st_size
    return file_count, total_bytes


def archive_session_history(
    store: SessionArchiveStoreProtocol,
    session_id: str,
    *,
    retain_messages: int = DEFAULT_RETAIN_MESSAGES,
    retain_turns: int = DEFAULT_RETAIN_TURNS,
    archive_id: str | None = None,
) -> dict[str, object]:
    """Archive older messages and terminal turn files cleanly outside ``turns/``.

    Strictly refuses with ``ValueError`` (without mutating any files) when
    ``session.active_turn_id`` is non-null or any turn in ``turns/`` is not in
    ``TERMINAL_TURN_STATES`` (including ``queued``, ``starting``, ``running``).
    Preserves ``session.json`` untouched and swaps ``messages.jsonl`` atomically
    only after writing and verifying the archive bundle and manifest.
    """
    from ...chat_store import CHAT_TURN_SCHEMA_VERSION, TERMINAL_TURN_STATES, _opaque_id, _read_json, utc_now

    session_token = _opaque_id(session_id, field="session_id")
    keep_messages = _validate_non_negative_int(retain_messages, field="retain_messages")
    keep_turns = _validate_non_negative_int(retain_turns, field="retain_turns")
    chosen_archive_id = (
        _opaque_id(archive_id, field="archive_id")
        if archive_id is not None
        else f"archive-{datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}-{uuid.uuid4().hex[:8]}"
    )

    session_dir = store._session_dir(session_token)
    messages_path = session_dir / "messages.jsonl"
    turns_dir = session_dir / "turns"

    with (
        store._locked_session_path(session_token, "archive_session_history"),
        exclusive_file_lock(messages_path, agent_id="loopx-chat", operation="archive_session_messages"),
    ):
        session = store.load_session(session_token)
        if session is None:
            raise KeyError("chat session was not found")
        if session.get("active_turn_id"):
            raise ValueError(
                f"cannot archive session while active_turn_id={session.get('active_turn_id')!r} is present"
            )
        turn_entries = _inspect_turns(
            turns_dir,
            session_id=session_token,
            turn_schema_version=CHAT_TURN_SCHEMA_VERSION,
            terminal_turn_states=TERMINAL_TURN_STATES,
            read_json=_read_json,
        )

        raw_bytes = messages_path.read_bytes() if messages_path.exists() else b""
        archived_payload, retained_payload, archived_msg_count, retained_msg_count = _partition_jsonl_bytes(
            raw_bytes, keep_messages
        )
        before_msg_count = archived_msg_count + retained_msg_count
        before_msg_bytes = len(raw_bytes)
        before_turns_files, before_turns_bytes = _turns_dir_stats(turns_dir)

        known_turn_ids = {entry.turn_id for entry in turn_entries}
        referenced_ids = _referenced_turn_ids(session, retained_payload, known_turn_ids)
        newest_ids = {entry.turn_id for entry in (turn_entries[-keep_turns:] if keep_turns > 0 else [])}
        retained_turn_ids = newest_ids | referenced_ids

        archived_turns = [entry for entry in turn_entries if entry.turn_id not in retained_turn_ids]
        if archived_msg_count == 0 and not archived_turns:
            return {
                "ok": True,
                "archived": False,
                "reason": "within_retention_limits",
                "session_id": session_token,
                "archive_dir": None,
                "before_message_count": before_msg_count,
                "after_message_count": before_msg_count,
                "before_message_bytes": before_msg_bytes,
                "after_message_bytes": before_msg_bytes,
                "before_turn_count": len(turn_entries),
                "after_turn_count": len(turn_entries),
                "before_turns_dir_files": before_turns_files,
                "after_turns_dir_files": before_turns_files,
                "before_turns_dir_bytes": before_turns_bytes,
                "after_turns_dir_bytes": before_turns_bytes,
            }

        archives_root = session_dir / "archives"
        archives_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(archives_root, 0o700)
        archive_dir = archives_root / chosen_archive_id
        if archive_dir.exists():
            raise FileExistsError(f"archive directory already exists: {chosen_archive_id}")

        staging_dir = archives_root / f".{chosen_archive_id}.staging-{uuid.uuid4().hex[:8]}"
        staging_dir.mkdir(mode=0o700)
        os.chmod(staging_dir, 0o700)
        archived_turn_ids: list[str] = []
        removed_turn_paths: list[Path] = []
        removed_lock_paths: list[Path] = []
        created_at = utc_now()
        try:
            archived_sha256 = hashlib.sha256(archived_payload).hexdigest()
            retained_sha256 = hashlib.sha256(retained_payload).hexdigest()
            original_sha256 = hashlib.sha256(raw_bytes).hexdigest()

            staged_messages_path = staging_dir / "messages.archived.jsonl"
            write_bytes_atomic(
                staged_messages_path,
                archived_payload,
                mode=0o600,
                directory_mode=0o700,
                fsync_directory=True,
            )
            written_bytes = staged_messages_path.read_bytes()
            if len(written_bytes) != len(archived_payload) or hashlib.sha256(written_bytes).hexdigest() != archived_sha256:
                raise OSError("archived messages digest verification failed")
            del written_bytes

            staging_turns_dir = staging_dir / "turns"
            staging_turns_dir.mkdir(mode=0o700)
            os.chmod(staging_turns_dir, 0o700)

            for entry in archived_turns:
                store.flush_events(session_token, entry.turn_id)
                write_bytes_atomic(
                    staging_turns_dir / entry.json_path.name,
                    entry.json_path.read_bytes(),
                    mode=0o600,
                    directory_mode=0o700,
                    fsync_directory=True,
                )
                removed_turn_paths.append(entry.json_path)
                if entry.events_path is not None and entry.events_path.exists():
                    write_bytes_atomic(
                        staging_turns_dir / entry.events_path.name,
                        entry.events_path.read_bytes(),
                        mode=0o600,
                        directory_mode=0o700,
                        fsync_directory=True,
                    )
                    removed_turn_paths.append(entry.events_path)
                for suffix in _STALE_TURN_LOCK_SUFFIXES:
                    lock_path = turns_dir / f"{entry.turn_id}{suffix}"
                    if lock_path.exists():
                        removed_lock_paths.append(lock_path)
                archived_turn_ids.append(entry.turn_id)

            removed_names = {p.name for p in removed_turn_paths} | {p.name for p in removed_lock_paths}
            planned_after_files = 0
            planned_after_bytes = 0
            if turns_dir.exists():
                with os.scandir(turns_dir) as it:
                    for dir_entry in it:
                        if not dir_entry.is_file(follow_symlinks=False) or dir_entry.name in removed_names:
                            continue
                        planned_after_files += 1
                        with suppress(OSError):
                            planned_after_bytes += dir_entry.stat(follow_symlinks=False).st_size

            after_turn_count = len(turn_entries) - len(archived_turn_ids)
            removed_stale_locks = len(removed_lock_paths)
            manifest: dict[str, object] = {
                "schema_version": CHAT_SESSION_ARCHIVE_MANIFEST_SCHEMA_VERSION,
                "archive_id": chosen_archive_id,
                "session_id": session_token,
                "created_at": created_at,
                "retain_messages": keep_messages,
                "retain_turns": keep_turns,
                "before_message_count": before_msg_count,
                "before_message_bytes": before_msg_bytes,
                "original_messages_sha256": original_sha256,
                "archived_message_count": archived_msg_count,
                "archived_message_bytes": len(archived_payload),
                "messages_archived_sha256": archived_sha256,
                "retained_message_count": retained_msg_count,
                "retained_message_bytes": len(retained_payload),
                "retained_messages_sha256": retained_sha256,
                "before_turn_count": len(turn_entries),
                "archived_turn_count": len(archived_turn_ids),
                "retained_turn_count": after_turn_count,
                "referenced_turn_count": len(referenced_ids),
                "before_turns_dir_files": before_turns_files,
                "after_turns_dir_files": planned_after_files,
                "before_turns_dir_bytes": before_turns_bytes,
                "after_turns_dir_bytes": planned_after_bytes,
                "removed_stale_turn_lock_files": removed_stale_locks,
                "rollback": {
                    "precondition": "Ensure active_turn_id is null and no queued/starting/running turns exist.",
                    "messages_restore": "Concatenate archives/<archive_id>/messages.archived.jsonl before current messages.jsonl atomically under session/messages locks.",
                    "turns_restore": "Move archives/<archive_id>/turns/*.json and *.events.jsonl back into turns/.",
                },
            }
            write_json_atomic(
                staging_dir / "manifest.json",
                manifest,
                mode=0o600,
                directory_mode=0o700,
                fsync_directory=True,
                indent=2,
                sort_keys=True,
            )
            os.replace(staging_dir, archive_dir)
        except Exception:
            shutil.rmtree(staging_dir, ignore_errors=True)
            raise

        archived_messages_path = archive_dir / "messages.archived.jsonl"
        manifest_path = archive_dir / "manifest.json"
        if archived_msg_count > 0:
            write_bytes_atomic(
                messages_path,
                retained_payload,
                mode=0o600,
                preserve_mode=messages_path.exists(),
                directory_mode=0o700,
                fsync_directory=True,
            )
        for path in removed_turn_paths:
            path.unlink(missing_ok=True)
        for lock_path in removed_lock_paths:
            lock_path.unlink(missing_ok=True)
        after_turns_files, after_turns_bytes = _turns_dir_stats(turns_dir)

        store.invalidate_session_caches(session_token, archived_turn_ids=tuple(archived_turn_ids))
        return {
            "ok": True,
            "archived": True,
            "session_id": session_token,
            "archive_id": chosen_archive_id,
            "archive_dir": str(archive_dir),
            "manifest_path": str(manifest_path),
            "messages_archived_path": str(archived_messages_path),
            "messages_archived_sha256": archived_sha256,
            "before_message_count": before_msg_count,
            "archived_message_count": archived_msg_count,
            "after_message_count": retained_msg_count,
            "before_message_bytes": before_msg_bytes,
            "archived_message_bytes": len(archived_payload),
            "after_message_bytes": len(retained_payload),
            "before_turn_count": len(turn_entries),
            "archived_turn_count": len(archived_turn_ids),
            "after_turn_count": after_turn_count,
            "before_turns_dir_files": before_turns_files,
            "after_turns_dir_files": after_turns_files,
            "before_turns_dir_bytes": before_turns_bytes,
            "after_turns_dir_bytes": after_turns_bytes,
            "removed_stale_turn_lock_files": removed_stale_locks,
        }
