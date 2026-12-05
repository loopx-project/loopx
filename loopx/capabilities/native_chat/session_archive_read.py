"""Read original Chat evidence from committed session archives."""

from __future__ import annotations

from collections.abc import Iterator
import hashlib
import json
from pathlib import Path
from typing import Any

from .session_archive import CHAT_SESSION_ARCHIVE_MANIFEST_SCHEMA_VERSION


def _committed_archives(session_dir: Path, session_id: str) -> Iterator[tuple[Path, dict[str, Any]]]:
    archives = session_dir / "archives"
    if archives.is_symlink():
        raise ValueError("session archive directory is invalid")
    if not archives.exists():
        return
    for directory in sorted(archives.iterdir()):
        if directory.name.startswith("."):
            continue  # The archive writer has not published its staging directory.
        if directory.is_symlink() or not directory.is_dir():
            raise ValueError("published session archive is invalid")
        manifest_path = directory / "manifest.json"
        if manifest_path.is_symlink():
            raise ValueError("session archive manifest is invalid")
        manifest = json.loads(manifest_path.read_bytes())
        if (not isinstance(manifest, dict)
                or manifest.get("schema_version") != CHAT_SESSION_ARCHIVE_MANIFEST_SCHEMA_VERSION
                or manifest.get("session_id") != session_id
                or manifest.get("archive_id") != directory.name
                or manifest.get("commit_phase") != "committed"):
            raise ValueError("session archive is not a committed archive for this session")
        yield directory, manifest


def archived_turn(session_dir: Path, session_id: str, client_turn_id: str, *,
                  turn_id: str | None = None) -> dict[str, Any] | None:
    """Resolve the frozen client identity without restoring a Turn to the live store."""
    from ...chat_store import CHAT_TURN_SCHEMA_VERSION, TERMINAL_TURN_STATES, _opaque_id, _read_json

    match = None
    for directory, manifest in _committed_archives(session_dir, session_id):
        turn_ids = manifest.get("archived_turn_ids")
        if (not isinstance(turn_ids, list)
                or any(not isinstance(value, str) or _opaque_id(value, field="turn_id") != value
                       or value in {".", ".."} for value in turn_ids)
                or len(turn_ids) != manifest.get("archived_turn_count")
                or len(set(turn_ids)) != len(turn_ids)):
            raise ValueError("invalid archived Turn inventory")
        turns_dir = directory / "turns"
        if turns_dir.is_symlink():
            raise ValueError("invalid archived Turn directory")
        for identifier in turn_ids:
            if turn_id is not None and identifier != turn_id:
                continue
            path = turns_dir / f"{identifier}.json"
            if path.is_symlink():
                raise ValueError("invalid archived Turn file")
            turn = _read_json(path)
            if (turn.get("schema_version") != CHAT_TURN_SCHEMA_VERSION
                    or turn.get("session_id") != session_id or turn.get("turn_id") != identifier
                    or turn.get("status") not in TERMINAL_TURN_STATES):
                raise ValueError("archived Turn does not match its manifest")
            if turn.get("client_turn_id") == client_turn_id:
                if match is not None:
                    raise ValueError("original client Turn is ambiguous across session archives")
                match = turn
    return match


def archived_message(session_dir: Path, session_id: str, message_id: str) -> dict[str, Any] | None:
    """Read a unique original message, verifying each archived journal's digest."""
    match = None
    needle = message_id.encode("ascii")  # Chat message ids are validated opaque tokens.
    for directory, manifest in _committed_archives(session_dir, session_id):
        path = directory / "messages.archived.jsonl"
        if path.is_symlink():
            raise ValueError("invalid archived message file")
        digest = hashlib.sha256()
        size = 0
        with path.open("rb") as rows:
            for line in rows:
                digest.update(line)
                size += len(line)
                if needle not in line:
                    continue
                row = json.loads(line)
                if isinstance(row, dict) and row.get("message_id") == message_id:
                    if match is not None:
                        raise ValueError("original message is ambiguous across session archives")
                    match = row
        if (size != manifest.get("archived_message_bytes")
                or digest.hexdigest() != manifest.get("messages_archived_sha256")):
            raise ValueError("archived message journal does not match its manifest")
    return match
