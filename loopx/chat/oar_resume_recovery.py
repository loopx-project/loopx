"""Strict Core-ledger proof for replacing an unstarted OAR upstream thread.

This module deliberately lives outside :mod:`loopx.chat.store`: resume recovery
is an OAR policy consumer of the durable Chat ledger, not a store primitive.
"""
from __future__ import annotations

from collections.abc import Mapping
import json
from pathlib import Path
from typing import Any

from ..control_plane.collaboration.source_chat_observation import (
    CHAT_TURN_SCHEMA_VERSION,
    _opaque_id,
    _read_json,
)

# Events Core can persist while preparing manager/project context, before the
# OAR adapter emits ``turn.started`` or any provider/tool activity.
_CORE_PRE_DELIVERY_EVENT_KINDS = frozenset({
    "turn.queued",
    "agent.phase",
    "manager.context",
    "turn.failed",
})
_CORE_PRE_DELIVERY_PHASES = frozenset({"manager_context"})
_UPSTREAM_OUTPUT_MESSAGE_ROLES = frozenset({"agent", "assistant"})


def _events_prove_pre_delivery(path: Path, *, required: bool) -> bool:
    """Validate a complete Core preparation journal.

    ``required`` is true when ``started_at``/``first_event_at`` means the Turn
    reached Core execution. In that case a missing or empty journal cannot prove
    non-delivery. When not required, an absent journal preserves the legacy
    pre-start proof, but any present journal must still be valid and whitelisted.
    """
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return not required
    except OSError:
        return False
    if not raw.strip():
        return False
    try:
        lines = raw.splitlines()
        for line in lines:
            event = json.loads(line)
            if not isinstance(event, dict):
                return False
            kind = event.get("kind")
            if kind not in _CORE_PRE_DELIVERY_EVENT_KINDS:
                return False
            if kind != "agent.phase":
                continue
            payload = event.get("payload")
            if not isinstance(payload, Mapping):
                payload = {}
            # Accept the normalized top-level phase used by readback fixtures,
            # but real durable events carry it inside ``payload``.
            phase = payload.get("phase", event.get("phase"))
            if phase not in _CORE_PRE_DELIVERY_PHASES:
                return False
    except (UnicodeDecodeError, json.JSONDecodeError):
        return False
    return True


def _turn_has_prior_activity(turn: Mapping[str, Any], events_path: Path, *, current: bool) -> bool:
    """Return True unless this Turn is proven not to have reached upstream."""
    status = turn.get("status")
    started_at = turn.get("started_at")
    first_event_at = turn.get("first_event_at")
    if current and status in {"queued", "starting"}:
        # The admitted current Turn is excluded as prior history. A stale
        # started checkpoint on a still-queued row is not a valid exclusion.
        if status == "queued" and started_at:
            return True
    elif status == "failed":
        pass
    elif status in {"timed_out", "interrupted"}:
        # A started interrupted/timed-out Turn may have reached the provider.
        if started_at or first_event_at:
            return True
    else:
        return True

    # Hard evidence of upstream invocation/output always blocks, including on
    # the currently accepted Turn.
    if turn.get("upstream_turn_id"):
        return True
    if turn.get("response") is not None:
        return True
    if turn.get("execution_dispatch") not in {None, "pending"}:
        return True
    delta_count = turn.get("delta_count")
    if delta_count is not None and (type(delta_count) is not int or delta_count != 0):
        return True

    if status == "failed" or current:
        required_events = bool(first_event_at) or (status == "failed" and bool(started_at))
        if not _events_prove_pre_delivery(events_path, required=required_events):
            return True
    return False


def has_prior_upstream_activity(
    store: Any, session_id: str, *, excluded_turn_id: str | None = None,
) -> bool:
    """Return True for any prior delivery/output or unclassifiable evidence.

    Unreadable/invalid turn, message, archive, or native-result evidence raises
    instead of being treated as empty. Callers must fail closed on exceptions.
    """
    token = _opaque_id(session_id, field="session_id")
    excluded = (
        _opaque_id(excluded_turn_id, field="turn_id")
        if excluded_turn_id is not None else None
    )
    session_dir = store._session_dir(token)

    for message in store.messages(token, strict=True):
        if (message.get("role") in _UPSTREAM_OUTPUT_MESSAGE_ROLES
                and message.get("turn_id") != excluded):
            return True

    def inspect_turn(path: Path, turn_id: str, *, current: bool) -> bool:
        if path.is_symlink():
            raise ValueError("chat Turn path is invalid")
        turn = _read_json(path)
        if (turn.get("schema_version") != CHAT_TURN_SCHEMA_VERSION
                or turn.get("session_id") != token or turn.get("turn_id") != turn_id):
            raise ValueError("chat Turn identity is invalid")
        return _turn_has_prior_activity(
            turn, path.with_suffix(".events.jsonl"), current=current,
        )

    turns_dir = session_dir / "turns"
    for path in sorted(turns_dir.glob("*.json")):
        turn_id = path.stem
        if inspect_turn(path, turn_id, current=turn_id == excluded):
            return True

    native_results = session_dir / "native-results"
    if native_results.is_dir():
        for path in sorted(native_results.glob("*.json")):
            if path.stem != excluded:
                return True

    # Archiving moves terminal Turns and message prefixes out of the live
    # journals. They remain authoritative evidence that must block reset.
    from ..capabilities.native_chat.session_archive_read import (
        _committed_archives,
        _read_archived_journal,
    )

    for directory, manifest in _committed_archives(session_dir, token):
        archived_ids = manifest.get("archived_turn_ids")
        if not isinstance(archived_ids, list):
            raise ValueError("archived Turn inventory is unavailable")
        archived_turns = directory / "turns"
        for turn_id in archived_ids:
            if not isinstance(turn_id, str):
                raise ValueError("archived Turn id is invalid")
            if inspect_turn(archived_turns / f"{turn_id}.json", turn_id, current=False):
                return True
        journal = directory / "messages.archived.jsonl"
        if manifest.get("archived_message_count") or journal.exists():
            _read_archived_journal(directory, manifest)
            from .store import _read_jsonl

            for message in _read_jsonl(journal, raise_on_error=True, strict=True):
                if message.get("role") in _UPSTREAM_OUTPUT_MESSAGE_ROLES:
                    return True
    return False
