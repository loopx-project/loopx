"""Read original Chat evidence from committed session archives."""

from __future__ import annotations

from collections.abc import Iterator
import hashlib
import json
from pathlib import Path
from typing import TYPE_CHECKING, Any

from ...control_plane.collaboration.source_chat_observation import original_return_message_anchor
from ...control_plane.runtime.time import parse_timestamp
from .session_archive import CHAT_SESSION_ARCHIVE_MANIFEST_SCHEMA_VERSION, _RESUMABLE_COMMIT_PHASES

if TYPE_CHECKING:
    from ...chat_store import ChatSessionStore


def _committed_archives(
    session_dir: Path, session_id: str, *, verified_live_origin: bool = False,
) -> Iterator[tuple[Path, dict[str, Any]]]:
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
        try:
            manifest = json.loads(manifest_path.read_bytes())
        except (FileNotFoundError, UnicodeDecodeError, json.JSONDecodeError):
            if verified_live_origin:
                continue
            raise
        if (not isinstance(manifest, dict)
                or manifest.get("schema_version") != CHAT_SESSION_ARCHIVE_MANIFEST_SCHEMA_VERSION
                or manifest.get("session_id") != session_id
                or manifest.get("archive_id") != directory.name):
            raise ValueError("session archive manifest does not match this session")
        phase = manifest.get("commit_phase")
        if phase != "committed":
            if verified_live_origin and isinstance(phase, str) and phase in _RESUMABLE_COMMIT_PHASES:
                continue
            raise ValueError("session archive is not committed")
        yield directory, manifest


def _archived_turn_candidates(
    session_dir: Path, session_id: str, client_turn_id: str, *, turn_id: str | None = None,
    verified_live_origin: bool = False,
) -> Iterator[dict[str, Any]]:
    """Read validated Turns from committed archives without restoring them."""
    from ...chat_store import CHAT_TURN_SCHEMA_VERSION, TERMINAL_TURN_STATES, _opaque_id, _read_json

    for directory, manifest in _committed_archives(session_dir, session_id, verified_live_origin=verified_live_origin):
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
                yield turn


def archived_turn(
    session_dir: Path, session_id: str, client_turn_id: str, *, turn_id: str | None = None,
) -> dict[str, Any] | None:
    """Resolve one frozen Turn identity, rejecting duplicate archived copies."""
    match = None
    for candidate in _archived_turn_candidates(session_dir, session_id, client_turn_id, turn_id=turn_id):
        if match is not None:
            raise ValueError("original client Turn is ambiguous across session archives")
        match = candidate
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


def _initial_delivery_receipt_matches(turn: dict[str, Any], route: dict[str, Any]) -> bool:
    response = turn.get("response")
    if not isinstance(response, dict):
        return False
    singular = response.get("context_handoff_receipt")
    receipts = response.get("context_handoff_receipts")
    if receipts is None:
        receipts = [singular]
    elif singular is not None or not isinstance(receipts, list):
        return False
    matches = [receipt for receipt in receipts if isinstance(receipt, dict)
               and receipt.get("request_id") == route["request_id"]]
    return (len(matches) == 1 and matches[0].get("status") == "delivered"
            and matches[0].get("replayed") is False
            and all(matches[0].get(key) == route.get(key) for key in ("goal_id", "agent_id", "goal_ref")))


def live_legacy_return_anchor(
    store: ChatSessionStore, route: dict[str, Any], turn: dict[str, Any],
) -> str | None:
    """Confirm the legacy request's original user message is still live."""
    if (route.get("turn_id") is not None
            or turn.get("session_id") != route["session_id"]
            or turn.get("client_turn_id") != route["client_turn_id"]
            or not _initial_delivery_receipt_matches(turn, route)):
        return None
    created_at = parse_timestamp(turn.get("created_at"))
    registered_at = parse_timestamp(route.get("registered_at"))
    if created_at is None or registered_at is None or created_at > registered_at:
        return None  # A later reuse of the client ID cannot prove the original source.
    anchor = original_return_message_anchor(store.root.parent, {**route, "turn_id": turn["turn_id"]})
    acceptance = turn.get("_acceptance")
    if isinstance(acceptance, dict) and acceptance.get("message_id") != anchor:
        return None
    return anchor


def original_return_turn(
    store: ChatSessionStore, route: dict[str, Any], *, turn_id: str | None = None,
) -> dict[str, Any] | None:
    """Resolve the original Turn with archived history as a trusted source."""
    session_id, client_id = route["session_id"], route["client_turn_id"]
    session_dir = store._session_dir(session_id)
    pinned_id = route.get("turn_id")
    if pinned_id is not None:
        if turn_id is not None and turn_id != pinned_id:
            return None
        turn = store.load_turn(session_id, pinned_id)
        if turn is None:
            turn = archived_turn(session_dir, session_id, client_id, turn_id=pinned_id)
        if turn is not None and turn.get("turn_id") != pinned_id:
            return None
    else:
        live = store.turn_for_client(session_id, client_id)
        candidates = {live["turn_id"]: live} if live is not None else {}
        # A verified live origin does not depend on an unavailable manifest.
        # Still reject contradictory identities from committed, readable archives.
        verified_live_origin = live is not None and live_legacy_return_anchor(store, route, live) is not None
        for candidate in _archived_turn_candidates(
            session_dir, session_id, client_id, verified_live_origin=verified_live_origin,
        ):
            identifier = candidate["turn_id"]
            if identifier in candidates:
                raise ValueError("duplicate Turn identity in original return history")
            candidates[identifier] = candidate
        if len(candidates) > 1:
            # A client id can be reused after archival. Only the unique
            # first-delivery receipt identifies the original legacy Turn.
            originals = [candidate for candidate in candidates.values()
                         if _initial_delivery_receipt_matches(candidate, route)]
            turn = originals[0] if len(originals) == 1 else None
        else:
            turn = next(iter(candidates.values()), None)
    if (turn is not None and turn.get("client_turn_id") == client_id and turn.get("session_id") == session_id
            and (turn_id is None or turn.get("turn_id") == turn_id)):
        return turn
    return None
