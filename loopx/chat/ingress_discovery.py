"""Chat Turn discovery and verified client-turn hint caches."""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable, Collection, Iterator, Mapping
from functools import cached_property
import json
from pathlib import Path
import re
from threading import Lock
from typing import cast

from ..capabilities.native_chat.file_discovery import FileChatDiscovery, iter_directory_entries
from .ingress_common import (
    ChatTurnAcceptanceReadError,
    IngressStoreHostProtocol,
    NONTERMINAL_TURN_STATES,
    is_valid_turn_record,
    read_chat_json,
)

_CLIENT_TURN_HINT_MAX_SESSIONS = 64
_CLIENT_TURN_HINT_MAX_PER_SESSION = 2048
_LARGE_TERMINAL_TURN_PROBE_MIN_BYTES = 4096
_LARGE_TERMINAL_TURN_PREFIX_RE = re.compile(
    rb'^\{\s*"schema_version"\s*:\s*"loopx_chat_turn_state_v1"\s*,'
    rb'\s*"turn_id"\s*:\s*"([A-Za-z0-9._-]+)"\s*,'
    rb'\s*"session_id"\s*:\s*"([A-Za-z0-9._-]+)"\s*,'
    rb'(?:\s*"goal_instance_id"\s*:\s*(?:"[^"\\]*"|null)\s*,)?'
    rb'\s*"client_turn_id"\s*:\s*(?:"([^"\\]*)"|(null))\s*,'
    rb'\s*"status"\s*:\s*"([a-z_]+)"\s*,'
)


def _probe_large_terminal_turn_header(
    path: Path,
    session_id: str,
    size: int,
    terminal_statuses: Collection[str],
) -> dict[str, object] | None:
    """Read terminal metadata without parsing a large Turn attachment body."""
    if size <= _LARGE_TERMINAL_TURN_PROBE_MIN_BYTES:
        return None
    try:
        with path.open("rb") as handle:
            head = handle.read(1024)
            handle.seek(max(0, size - 16))
            tail = handle.read(16)
    except OSError:
        return None
    if not tail.rstrip().endswith(b"}"):
        return None
    match = _LARGE_TERMINAL_TURN_PREFIX_RE.match(head)
    if match is None:
        return None
    turn_id_bytes, session_bytes, client_bytes, client_null, status_bytes = match.groups()
    try:
        turn_id = turn_id_bytes.decode("utf-8")
        observed_session_id = session_bytes.decode("utf-8")
        status = status_bytes.decode("utf-8")
        client_id = (
            None
            if client_null is not None
            else client_bytes.decode("utf-8")
            if client_bytes is not None
            else None
        )
    except UnicodeDecodeError:
        return None
    if turn_id != path.stem or observed_session_id != session_id or status not in terminal_statuses:
        return None
    return {
        "schema_version": "loopx_chat_turn_state_v1",
        "turn_id": turn_id,
        "session_id": session_id,
        "client_turn_id": client_id,
        "status": status,
    }


class TurnDiscoveryCacheMixin:
    """Per-store discovery and verified client-turn hint caches."""

    @cached_property
    def _terminal_turn_discovery(self) -> FileChatDiscovery:
        return FileChatDiscovery()

    @cached_property
    def _strict_terminal_turn_discovery(self) -> FileChatDiscovery:
        return FileChatDiscovery()

    @cached_property
    def _client_turn_hints_lock(self) -> Lock:
        return Lock()

    @cached_property
    def _client_turn_hints(self) -> OrderedDict[str, OrderedDict[str, Path]]:
        return OrderedDict()

    def _remember_client_turn_hint(self, session_id: str, client_turn_id: str, path: Path) -> None:
        if not client_turn_id:
            return
        with self._client_turn_hints_lock:
            per_session = self._client_turn_hints.get(session_id)
            if per_session is None:
                per_session = OrderedDict()
                self._client_turn_hints[session_id] = per_session
            per_session[client_turn_id] = path
            per_session.move_to_end(client_turn_id)
            while len(per_session) > _CLIENT_TURN_HINT_MAX_PER_SESSION:
                per_session.popitem(last=False)
            self._client_turn_hints.move_to_end(session_id)
            while len(self._client_turn_hints) > _CLIENT_TURN_HINT_MAX_SESSIONS:
                self._client_turn_hints.popitem(last=False)

    def _lookup_client_turn_hint(self, session_id: str, client_turn_id: str) -> Path | None:
        if not client_turn_id:
            return None
        with self._client_turn_hints_lock:
            per_session = self._client_turn_hints.get(session_id)
            if per_session is None:
                return None
            self._client_turn_hints.move_to_end(session_id)
            hint = per_session.get(client_turn_id)
            if hint is not None:
                per_session.move_to_end(client_turn_id)
            return hint

    def _forget_client_turn_hint(self, session_id: str, client_turn_id: str) -> None:
        if not client_turn_id:
            return
        with self._client_turn_hints_lock:
            per_session = self._client_turn_hints.get(session_id)
            if per_session is not None:
                per_session.pop(client_turn_id, None)

    def _read_verified_client_hint(
        self,
        session_id: str,
        client_turn_id: str,
    ) -> dict[str, object] | None:
        from ..chat_store import CHAT_TURN_SCHEMA_VERSION, _read_json

        hint_path = self._lookup_client_turn_hint(session_id, client_turn_id)
        if hint_path is None:
            return None
        try:
            payload = _read_json(hint_path)
        except (OSError, ValueError):
            self._forget_client_turn_hint(session_id, client_turn_id)
            return None
        if (
            payload.get("schema_version") == CHAT_TURN_SCHEMA_VERSION
            and payload.get("session_id") == session_id
            and payload.get("turn_id") == hint_path.stem
            and payload.get("client_turn_id") == client_turn_id
        ):
            return cast(dict[str, object], payload)
        self._forget_client_turn_hint(session_id, client_turn_id)
        return None


def turn_discovery_rows(
    host: IngressStoreHostProtocol,
    session_id: str,
    turns_dir: Path,
    read: Callable[[Path], dict[str, object]],
) -> Iterator[tuple[Path, dict[str, object], dict[str, object] | None]]:
    """Iterate cached terminal observations or freshly parsed Chat Turn rows."""
    from ..chat_store import TERMINAL_TURN_STATES, _read_json
    from ..control_plane.collaboration.source_chat_observation import CHAT_TURN_SCHEMA_VERSION

    def terminal(path: Path, payload: Mapping[str, object]) -> dict[str, object] | None:
        status = payload.get("status")
        client_id = payload.get("client_turn_id")
        if (
            payload.get("schema_version") == CHAT_TURN_SCHEMA_VERSION
            and payload.get("session_id") == session_id
            and payload.get("turn_id") == path.stem
            and isinstance(status, str)
            and status in TERMINAL_TURN_STATES
            and (client_id is None or isinstance(client_id, str))
        ):
            return {
                "schema_version": CHAT_TURN_SCHEMA_VERSION,
                "session_id": session_id,
                "turn_id": path.stem,
                "status": status,
                "client_turn_id": client_id,
            }
        return None

    failed = getattr(host, "_last_read_error_paths", None)
    if isinstance(failed, dict):
        failed.pop(session_id, None)
    paths, known_fingerprints = iter_directory_entries(
        turns_dir,
        match=lambda name: name.endswith(".json") and not name.endswith(".events.json"),
    )
    fresh: dict[Path, dict[str, object]] = {}
    allow_header_probe = read is _read_json or read is read_chat_json

    def read_current(path: Path) -> dict[str, object]:
        if allow_header_probe:
            fingerprint = known_fingerprints.get(path)
            if (
                fingerprint is not None
                and len(fingerprint) >= 5
                and fingerprint[4] > _LARGE_TERMINAL_TURN_PROBE_MIN_BYTES
            ):
                probed = _probe_large_terminal_turn_header(
                    path,
                    session_id,
                    fingerprint[4],
                    TERMINAL_TURN_STATES,
                )
                if probed is not None:
                    return probed
        try:
            payload = read(path)
        except Exception:
            failed_map = getattr(host, "_last_read_error_paths", None)
            if not isinstance(failed_map, dict):
                failed_map = {}
                setattr(host, "_last_read_error_paths", failed_map)
            failed_map[session_id] = path
            raise
        fresh[path] = payload
        return payload

    discovery = (
        host._terminal_turn_discovery
        if allow_header_probe
        else host._strict_terminal_turn_discovery
    )
    # Full-JSON-validated terminal observations may safely warm non-strict
    # discovery, while header-probed observations never flow into strict reads.
    mirror_to = None if allow_header_probe else host._terminal_turn_discovery
    for path, observation, _ in discovery.rows_with_fingerprints(
        turns_dir,
        paths,
        read=read_current,
        project=terminal,
        known_fingerprints=known_fingerprints,
        copy_cached=False,
        mirror_to=mirror_to,
    ):
        yield path, observation, fresh.pop(path, None)


def read_strict_turn_state(path: Path, *, session_id: str) -> dict[str, object]:
    from ..chat_store import CHAT_TURN_SCHEMA_VERSION, TERMINAL_TURN_STATES

    try:
        payload: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise OSError("Queued Turn state is unreadable") from exc
    if not is_valid_turn_record(
        payload,
        schema_version=CHAT_TURN_SCHEMA_VERSION,
        valid_statuses=TERMINAL_TURN_STATES | NONTERMINAL_TURN_STATES,
        session_id=session_id,
        turn_id=path.stem,
    ):
        raise OSError("Queued Turn state is invalid")
    return payload


def admission_turn_rows(
    host: IngressStoreHostProtocol,
    session_id: str,
    turns_dir: Path,
) -> Iterator[tuple[Path, dict[str, object], dict[str, object] | None]]:
    def read(path: Path) -> dict[str, object]:
        return read_strict_turn_state(path, session_id=session_id)

    try:
        yield from host._turn_discovery_rows(session_id, turns_dir, read)
    except OSError as exc:
        raise ChatTurnAcceptanceReadError(
            "Existing Chat Turn state could not be verified; retry the same client_turn_id."
        ) from exc


def matched_discovered_turn(
    session_id: str,
    client_id: str,
    path: Path,
    fresh: dict[str, object] | None,
) -> dict[str, object]:
    """Validate and return the complete Turn record matched during discovery."""
    from ..control_plane.collaboration.source_chat_observation import CHAT_TURN_SCHEMA_VERSION

    unavailable = "Matched Chat Turn is unavailable; retry the same client_turn_id."
    try:
        payload = fresh if fresh is not None else read_strict_turn_state(path, session_id=session_id)
    except OSError as exc:
        raise ChatTurnAcceptanceReadError(unavailable) from exc
    if (
        payload.get("schema_version") != CHAT_TURN_SCHEMA_VERSION
        or payload.get("session_id") != session_id
        or payload.get("turn_id") != path.stem
        or payload.get("client_turn_id") != client_id
    ):
        raise ChatTurnAcceptanceReadError(unavailable)
    return payload


def turn_for_client(
    host: IngressStoreHostProtocol,
    session_id: str,
    client_turn_id: str,
    *,
    observe_client: Callable[[str], None] | None = None,
) -> dict[str, object] | None:
    """Return the verified match. Only a miss visits every other client ID."""
    hinted = host._read_verified_client_hint(session_id, client_turn_id)
    if hinted is not None:
        return hinted
    turns_dir = host._session_dir(session_id) / "turns"
    if not turns_dir.is_dir():
        return None
    for path, observation, fresh in host._turn_discovery_rows(session_id, turns_dir, read_chat_json):
        client = observation.get("client_turn_id")
        if client != client_turn_id:
            if observe_client is not None and isinstance(client, str):
                observe_client(client)
            continue
        matched = host._matched_discovered_turn(session_id, client_turn_id, path, fresh)
        host._remember_client_turn_hint(session_id, client_turn_id, path)
        return matched
    return None
