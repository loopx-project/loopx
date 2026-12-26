"""Fail-closed archival rotation for bloated native Chat session journals and turn files."""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import AbstractContextManager, suppress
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
_RESUMABLE_COMMIT_PHASES = frozenset({"archive_published", "messages_truncated"})


class SessionArchiveStoreProtocol(Protocol):
    """Subset of ``ChatSessionStore`` needed for locked archival rotation."""

    def _session_dir(self, session_id: str) -> Path: ...

    def _locked_session_path(self, session_id: str, operation: str) -> AbstractContextManager[Path]: ...

    def load_session(self, session_id: str) -> dict[str, object] | None: ...

    def flush_events(self, session_id: str, turn_id: str) -> int: ...

    def locked_turn_events(self, session_id: str, turn_id: str) -> AbstractContextManager[Path]: ...

    def locked_session_maintenance(self, session_id: str, operation: str) -> AbstractContextManager[Path]: ...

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


def _write_manifest(manifest_path: Path, manifest: Mapping[str, object]) -> None:
    write_json_atomic(
        manifest_path,
        manifest,
        mode=0o600,
        directory_mode=0o700,
        fsync_directory=True,
        indent=2,
        sort_keys=True,
    )


def _load_resumable_manifest(
    archive_dir: Path,
    *,
    session_token: str,
    chosen_archive_id: str,
    keep_messages: int,
    keep_turns: int,
    raw_bytes: bytes,
) -> dict[str, object]:
    """Return verified manifest for an incomplete archive commit, else fail closed."""
    manifest_path = archive_dir / "manifest.json"
    archived_messages_path = archive_dir / "messages.archived.jsonl"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise FileExistsError(f"archive directory already exists: {chosen_archive_id}") from exc
    if not isinstance(manifest, dict):
        raise FileExistsError(f"archive directory already exists: {chosen_archive_id}")
    commit_phase = manifest.get("commit_phase")
    if commit_phase not in _RESUMABLE_COMMIT_PHASES:
        raise FileExistsError(f"archive directory already exists: {chosen_archive_id}")
    if (
        manifest.get("schema_version") != CHAT_SESSION_ARCHIVE_MANIFEST_SCHEMA_VERSION
        or manifest.get("session_id") != session_token
        or manifest.get("archive_id") != chosen_archive_id
    ):
        raise FileExistsError(f"archive directory already exists: {chosen_archive_id}")
    if manifest.get("retain_messages") != keep_messages or manifest.get("retain_turns") != keep_turns:
        raise ValueError(
            f"incomplete archive {chosen_archive_id} retention parameters do not match existing manifest"
        )
    if not archived_messages_path.is_file():
        raise ValueError(f"incomplete archive {chosen_archive_id} is missing messages.archived.jsonl")
    archived_bytes = archived_messages_path.read_bytes()
    if (
        len(archived_bytes) != manifest.get("archived_message_bytes")
        or hashlib.sha256(archived_bytes).hexdigest() != manifest.get("messages_archived_sha256")
    ):
        raise ValueError(f"incomplete archive {chosen_archive_id} failed archived messages digest verification")
    raw_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    original_sha = manifest.get("original_messages_sha256")
    retained_sha = manifest.get("retained_messages_sha256")
    if commit_phase == "archive_published" and raw_sha256 not in {original_sha, retained_sha}:
        raise ValueError(
            f"cannot resume archive {chosen_archive_id}: live messages.jsonl changed after archive publish"
        )
    if commit_phase == "messages_truncated" and raw_sha256 != retained_sha:
        raise ValueError(
            f"cannot resume archive {chosen_archive_id}: live messages.jsonl changed after truncation"
        )
    return manifest


def _manifest_int(manifest: Mapping[str, object], key: str) -> int:
    value = manifest.get(key)
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f"archive manifest field {key!r} must be an integer")
    return value


def _parse_jsonl_rows(raw_bytes: bytes) -> list[dict[str, object]] | None:
    rows: list[dict[str, object]] = []
    for raw_line in raw_bytes.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue
        try:
            row = json.loads(stripped)
        except (UnicodeDecodeError, ValueError):
            return None
        if not isinstance(row, dict):
            return None
        rows.append(row)
    return rows


def _is_lossless_compacted_events(archived_bytes: bytes, live_bytes: bytes) -> bool:
    """Return True when live_bytes equals lossless replay-delta compaction of archived_bytes."""
    from ...chat.event_cache import _compacted_rows
    from ...chat.store import REPLAY_ONLY_EVENT_KINDS, TERMINAL_EVENT_KINDS

    archived_rows = _parse_jsonl_rows(archived_bytes)
    live_rows = _parse_jsonl_rows(live_bytes)
    if archived_rows is None or live_rows is None:
        return False
    expected = _compacted_rows(archived_rows, REPLAY_ONLY_EVENT_KINDS, TERMINAL_EVENT_KINDS)
    cleaned_live = [{k: v for k, v in row.items() if k != "_append_id"} for row in live_rows]
    cleaned_expected = [{k: v for k, v in row.items() if k != "_append_id"} for row in expected]
    return cleaned_live == cleaned_expected


def _reconcile_resumed_turn_files(
    chosen_archive_id: str,
    archive_turns_dir: Path,
    turn_id: str,
    json_path: Path,
    events_path: Path,
) -> None:
    """Ensure live turn files match, append-extend, or only replay-compact published copies."""
    compaction_marked = False
    if json_path.exists():
        archived_json = archive_turns_dir / json_path.name
        if not archived_json.is_file():
            raise ValueError(
                f"cannot resume archive {chosen_archive_id}: live turn {turn_id} metadata changed after archive publish"
            )
        live_json_bytes = json_path.read_bytes()
        archived_json_bytes = archived_json.read_bytes()
        if live_json_bytes != archived_json_bytes:
            try:
                live_meta = json.loads(live_json_bytes.decode("utf-8"))
                archived_meta = json.loads(archived_json_bytes.decode("utf-8"))
            except (UnicodeDecodeError, ValueError) as exc:
                raise ValueError(
                    f"cannot resume archive {chosen_archive_id}: live turn {turn_id} metadata changed after archive publish"
                ) from exc
            if (
                not isinstance(live_meta, dict)
                or not isinstance(archived_meta, dict)
                or "event_compaction_revision" not in live_meta
                or {k: v for k, v in live_meta.items() if k != "event_compaction_revision"}
                != {k: v for k, v in archived_meta.items() if k != "event_compaction_revision"}
            ):
                raise ValueError(
                    f"cannot resume archive {chosen_archive_id}: live turn {turn_id} metadata changed after archive publish"
                )
            compaction_marked = True
    if events_path.exists():
        live_bytes = events_path.read_bytes()
        archived_events = archive_turns_dir / events_path.name
        archived_bytes = archived_events.read_bytes() if archived_events.is_file() else b""
        if live_bytes != archived_bytes:
            if compaction_marked and _is_lossless_compacted_events(archived_bytes, live_bytes):
                return
            if not live_bytes.startswith(archived_bytes):
                raise ValueError(
                    f"cannot resume archive {chosen_archive_id}: live turn {turn_id} events diverged from published archive"
                )
            write_bytes_atomic(
                archived_events,
                live_bytes,
                mode=0o600,
                preserve_mode=archived_events.exists(),
                directory_mode=0o700,
                fsync_directory=True,
            )
            if archived_events.read_bytes() != live_bytes:
                raise OSError(f"archived events verification failed for turn {turn_id}")


def _commit_archive_phase(
    store: SessionArchiveStoreProtocol,
    *,
    session_token: str,
    chosen_archive_id: str,
    archive_dir: Path,
    manifest: dict[str, object],
    messages_path: Path,
    turns_dir: Path,
    retained_payload: bytes,
    already_truncated: bool,
    archived_turn_ids: list[str],
    before_turn_count: int,
    after_turn_count: int,
    before_turns_files: int,
    before_turns_bytes: int,
) -> dict[str, object]:
    archived_messages_path = archive_dir / "messages.archived.jsonl"
    archive_turns_dir = archive_dir / "turns"
    manifest_path = archive_dir / "manifest.json"
    archived_msg_count = _manifest_int(manifest, "archived_message_count")
    retained_msg_count = _manifest_int(manifest, "retained_message_count")
    before_msg_count = _manifest_int(manifest, "before_message_count")
    before_msg_bytes = _manifest_int(manifest, "before_message_bytes")
    archived_bytes_len = _manifest_int(manifest, "archived_message_bytes")
    retained_bytes_len = _manifest_int(manifest, "retained_message_bytes")
    archived_sha256 = str(manifest["messages_archived_sha256"])

    # Verify every archived turn before truncating live messages.jsonl so any
    # divergence aborts fail-closed without leaving messages_truncated.
    if not already_truncated:
        for turn_id in sorted(archived_turn_ids):
            with store.locked_turn_events(session_token, turn_id) as events_path:
                _reconcile_resumed_turn_files(
                    chosen_archive_id,
                    archive_turns_dir,
                    turn_id,
                    turns_dir / f"{turn_id}.json",
                    events_path,
                )

    if archived_msg_count > 0 and not already_truncated:
        write_bytes_atomic(
            messages_path,
            retained_payload,
            mode=0o600,
            preserve_mode=messages_path.exists(),
            directory_mode=0o700,
            fsync_directory=True,
        )
    if manifest.get("commit_phase") != "messages_truncated":
        manifest["commit_phase"] = "messages_truncated"
        _write_manifest(manifest_path, manifest)

    # Finalize one turn at a time so open lock file descriptors stay O(1).
    for turn_id in sorted(archived_turn_ids):
        with store.locked_turn_events(session_token, turn_id) as events_path:
            json_path = turns_dir / f"{turn_id}.json"
            _reconcile_resumed_turn_files(
                chosen_archive_id,
                archive_turns_dir,
                turn_id,
                json_path,
                events_path,
            )
            json_path.unlink(missing_ok=True)
            events_path.unlink(missing_ok=True)
            for suffix in _STALE_TURN_LOCK_SUFFIXES:
                (turns_dir / f"{turn_id}{suffix}").unlink(missing_ok=True)
    after_turns_files, after_turns_bytes = _turns_dir_stats(turns_dir)

    manifest["commit_phase"] = "committed"
    manifest["after_turns_dir_files"] = after_turns_files
    manifest["after_turns_dir_bytes"] = after_turns_bytes
    _write_manifest(manifest_path, manifest)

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
        "commit_phase": "committed",
        "before_message_count": before_msg_count,
        "archived_message_count": archived_msg_count,
        "after_message_count": retained_msg_count,
        "before_message_bytes": before_msg_bytes,
        "archived_message_bytes": archived_bytes_len,
        "after_message_bytes": retained_bytes_len,
        "before_turn_count": before_turn_count,
        "archived_turn_count": len(archived_turn_ids),
        "after_turn_count": after_turn_count,
        "before_turns_dir_files": before_turns_files,
        "after_turns_dir_files": after_turns_files,
        "before_turns_dir_bytes": before_turns_bytes,
        "after_turns_dir_bytes": after_turns_bytes,
        "removed_stale_turn_lock_files": _manifest_int(manifest, "removed_stale_turn_lock_files"),
    }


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
    from ...chat.store import CHAT_TURN_SCHEMA_VERSION, TERMINAL_TURN_STATES, _opaque_id, _read_json, utc_now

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

    from ...file_lock import exclusive_cross_runtime_file_lock

    with (
        store.locked_session_maintenance(session_token, "archive_session_maintenance"),
        store._locked_session_path(session_token, "archive_session_history"),
        exclusive_cross_runtime_file_lock(
            messages_path, agent_id="loopx-chat", operation="archive_session_messages"
        ),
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
        archives_root = session_dir / "archives"
        archive_dir = archives_root / chosen_archive_id

        if archive_dir.exists():
            resumable_manifest = _load_resumable_manifest(
                archive_dir,
                session_token=session_token,
                chosen_archive_id=chosen_archive_id,
                keep_messages=keep_messages,
                keep_turns=keep_turns,
                raw_bytes=raw_bytes,
            )
            before_turns_files, before_turns_bytes = _turns_dir_stats(turns_dir)
            raw_sha256 = hashlib.sha256(raw_bytes).hexdigest()
            already_truncated = raw_sha256 == resumable_manifest.get("retained_messages_sha256")
            if already_truncated:
                retained_payload = raw_bytes
            else:
                _, retained_payload, _, _ = _partition_jsonl_bytes(raw_bytes, keep_messages)
                if hashlib.sha256(retained_payload).hexdigest() != resumable_manifest.get("retained_messages_sha256"):
                    raise ValueError(f"cannot resume archive {chosen_archive_id}: retained digest mismatch")
            raw_turn_ids = resumable_manifest.get("archived_turn_ids")
            if not isinstance(raw_turn_ids, list) or not all(isinstance(tid, str) and tid for tid in raw_turn_ids):
                raise ValueError(f"incomplete archive {chosen_archive_id} is missing archived_turn_ids")
            archived_turn_ids = list(raw_turn_ids)
            return _commit_archive_phase(
                store,
                session_token=session_token,
                chosen_archive_id=chosen_archive_id,
                archive_dir=archive_dir,
                manifest=resumable_manifest,
                messages_path=messages_path,
                turns_dir=turns_dir,
                retained_payload=retained_payload,
                already_truncated=already_truncated,
                archived_turn_ids=archived_turn_ids,
                before_turn_count=_manifest_int(resumable_manifest, "before_turn_count"),
                after_turn_count=_manifest_int(resumable_manifest, "retained_turn_count"),
                before_turns_files=before_turns_files,
                before_turns_bytes=before_turns_bytes,
            )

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

        archives_root.mkdir(parents=True, exist_ok=True, mode=0o700)
        os.chmod(archives_root, 0o700)
        staging_dir = archives_root / f".{chosen_archive_id}.staging-{uuid.uuid4().hex[:8]}"
        staging_dir.mkdir(mode=0o700)
        os.chmod(staging_dir, 0o700)
        archived_turn_ids = []
        removed_names: set[str] = set()
        removed_stale_locks = 0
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

            for entry in sorted(archived_turns, key=lambda item: item.turn_id):
                with store.locked_turn_events(session_token, entry.turn_id) as events_path:
                    write_bytes_atomic(
                        staging_turns_dir / entry.json_path.name,
                        entry.json_path.read_bytes(),
                        mode=0o600,
                        directory_mode=0o700,
                        fsync_directory=True,
                    )
                    removed_names.add(entry.json_path.name)
                    if events_path.exists():
                        write_bytes_atomic(
                            staging_turns_dir / events_path.name,
                            events_path.read_bytes(),
                            mode=0o600,
                            directory_mode=0o700,
                            fsync_directory=True,
                        )
                        removed_names.add(events_path.name)
                    for suffix in _STALE_TURN_LOCK_SUFFIXES:
                        lock_path = turns_dir / f"{entry.turn_id}{suffix}"
                        if lock_path.exists():
                            removed_names.add(lock_path.name)
                            removed_stale_locks += 1
                    archived_turn_ids.append(entry.turn_id)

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
            manifest: dict[str, object] = {
                "schema_version": CHAT_SESSION_ARCHIVE_MANIFEST_SCHEMA_VERSION,
                "archive_id": chosen_archive_id,
                "session_id": session_token,
                "created_at": created_at,
                "commit_phase": "archive_published",
                "retain_messages": keep_messages,
                "retain_turns": keep_turns,
                "archived_turn_ids": archived_turn_ids,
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
            _write_manifest(staging_dir / "manifest.json", manifest)
            os.replace(staging_dir, archive_dir)
        except Exception:
            shutil.rmtree(staging_dir, ignore_errors=True)
            raise

        return _commit_archive_phase(
            store,
            session_token=session_token,
            chosen_archive_id=chosen_archive_id,
            archive_dir=archive_dir,
            manifest=manifest,
            messages_path=messages_path,
            turns_dir=turns_dir,
            retained_payload=retained_payload,
            already_truncated=False,
            archived_turn_ids=archived_turn_ids,
            before_turn_count=len(turn_entries),
            after_turn_count=after_turn_count,
            before_turns_files=before_turns_files,
            before_turns_bytes=before_turns_bytes,
        )
